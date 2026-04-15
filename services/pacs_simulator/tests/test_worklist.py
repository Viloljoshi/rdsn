"""Tests for app.worklist — header cache, alias learning, checkpoint state.

Broadcasts are intercepted by patching the events module reference inside
worklist; no real SSE clients are involved.
"""

import io
from unittest.mock import MagicMock

import pydicom
import pydicom.uid
import pytest
from pydicom.dataset import Dataset, FileMetaDataset


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_dicom_bytes(
    study_uid: str,
    *,
    sop_class_uid: str = "1.2.840.10008.5.1.4.1.1.2",
    patient_name: str | None = "Doe^Jane",
    patient_id: str | None = "PAT-001",
    accession: str | None = "ACC-001",
    modality: str | None = "CT",
    referring_physician: str | None = "Smith^Bob",
    institution: str | None = "Demo Hospital",
    study_date: str | None = "20260415",
) -> bytes:
    ds = Dataset()
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID = sop_class_uid
    ds.file_meta.MediaStorageSOPInstanceUID = pydicom.uid.generate_uid()
    ds.file_meta.TransferSyntaxUID = "1.2.840.10008.1.2.1"

    ds.SOPClassUID = sop_class_uid
    ds.SOPInstanceUID = pydicom.uid.generate_uid()
    ds.StudyInstanceUID = study_uid
    ds.SeriesInstanceUID = pydicom.uid.generate_uid()
    if patient_name is not None:
        ds.PatientName = patient_name
    if patient_id is not None:
        ds.PatientID = patient_id
    if accession is not None:
        ds.AccessionNumber = accession
    if modality is not None:
        ds.Modality = modality
    if referring_physician is not None:
        ds.ReferringPhysicianName = referring_physician
    if institution is not None:
        ds.InstitutionName = institution
    if study_date is not None:
        ds.StudyDate = study_date

    buf = io.BytesIO()
    pydicom.dcmwrite(buf, ds, write_like_original=False)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Fixture
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def reset_worklist(monkeypatch):
    """Clear worklist state between tests and intercept the events broadcast."""
    import app.worklist as wl

    wl.reset()
    fake_events = MagicMock()
    monkeypatch.setattr("app.events.broadcast", fake_events.broadcast)
    yield fake_events
    wl.reset()


# ---------------------------------------------------------------------------
# record_upload
# ---------------------------------------------------------------------------

def test_record_upload_caches_full_header_set():
    """record_upload extracts the full tag set and creates one row."""
    import app.worklist as wl

    uid = "1.2.3.upload.full"
    raw = _make_dicom_bytes(uid)
    snap = wl.record_upload(uid, "scan.dcm", raw)

    assert snap["study_uid"] == uid
    assert snap["alias_id"] is None
    assert snap["files_received"] == 1
    assert snap["headers"]["PatientName"] == "Doe^Jane"
    assert snap["headers"]["PatientID"] == "PAT-001"
    assert snap["headers"]["AccessionNumber"] == "ACC-001"
    assert snap["headers"]["Modality"] == "CT"
    assert snap["headers"]["ReferringPhysicianName"] == "Smith^Bob"
    assert snap["headers"]["StudyInstanceUID"] == uid
    assert snap["checkpoints"] == {
        "sent": "none", "anon": "none", "ai": "none", "result": "none",
    }
    assert snap["uploaded_at"] is not None


def test_record_upload_with_missing_tags_uses_none():
    """Tags absent from the DICOM dataset are stored as None, not raised."""
    import app.worklist as wl

    uid = "1.2.3.upload.missing"
    raw = _make_dicom_bytes(
        uid,
        patient_name=None,
        accession=None,
        referring_physician=None,
    )
    snap = wl.record_upload(uid, "scan.dcm", raw)

    assert snap["headers"]["PatientName"] is None
    assert snap["headers"]["AccessionNumber"] is None
    assert snap["headers"]["ReferringPhysicianName"] is None
    # Non-missing tags still populated
    assert snap["headers"]["StudyInstanceUID"] == uid
    assert snap["headers"]["Modality"] == "CT"


def test_second_file_for_same_study_increments_count_only():
    """A repeat upload for the same StudyInstanceUID does not re-parse headers."""
    import app.worklist as wl

    uid = "1.2.3.upload.repeat"
    raw1 = _make_dicom_bytes(uid, patient_name="Doe^Jane")
    raw2 = _make_dicom_bytes(uid, patient_name="DIFFERENT")  # ignored on second insert

    wl.record_upload(uid, "a.dcm", raw1)
    snap = wl.record_upload(uid, "b.dcm", raw2)

    assert snap["files_received"] == 2
    # Headers from the first upload stick (we don't overwrite).
    assert snap["headers"]["PatientName"] == "Doe^Jane"
    rows = wl.snapshot()
    assert len(rows) == 1


def test_unparseable_bytes_create_row_with_all_none_headers():
    """Garbage bytes don't crash; row created with all-None headers."""
    import app.worklist as wl

    uid = "file:garbage.dcm"
    snap = wl.record_upload(uid, "garbage.dcm", b"not dicom")

    assert snap["study_uid"] == uid
    assert all(v is None for v in snap["headers"].values())
    assert snap["files_received"] == 1


# ---------------------------------------------------------------------------
# apply_webhook
# ---------------------------------------------------------------------------

def test_apply_webhook_advances_sent_checkpoint_to_done():
    """`received` webhook flips Sent ✓."""
    import app.worklist as wl

    uid = "1.2.3.webhook.sent"
    wl.record_upload(uid, "x.dcm", _make_dicom_bytes(uid))
    snap = wl.apply_webhook(
        {"type": "study_status", "study_instance_uid": uid,
         "alias_id": None, "org_id": "demo", "status": "received"}
    )

    assert snap is not None
    assert snap["checkpoints"]["sent"] == "done"
    assert snap["last_status"] == "received"


def test_apply_webhook_anonymised_advances_three_checkpoints():
    """`anonymised` flips Sent ✓, Anon ✓, AI spinner."""
    import app.worklist as wl

    uid = "1.2.3.webhook.anon"
    wl.record_upload(uid, "x.dcm", _make_dicom_bytes(uid))
    snap = wl.apply_webhook(
        {"type": "study_status", "study_instance_uid": uid,
         "alias_id": "alias-abc", "org_id": "demo", "status": "anonymised"}
    )

    assert snap is not None
    assert snap["checkpoints"]["sent"] == "done"
    assert snap["checkpoints"]["anon"] == "done"
    assert snap["checkpoints"]["ai"] == "pending"
    assert snap["alias_id"] == "alias-abc"


def test_apply_webhook_learns_alias_id_lazily():
    """alias_id is None until the first webhook that includes it."""
    import app.worklist as wl

    uid = "1.2.3.webhook.alias"
    wl.record_upload(uid, "x.dcm", _make_dicom_bytes(uid))
    s1 = wl.apply_webhook(
        {"study_instance_uid": uid, "alias_id": None,
         "org_id": "demo", "status": "received"}
    )
    s2 = wl.apply_webhook(
        {"study_instance_uid": uid, "alias_id": "alias-xyz",
         "org_id": "demo", "status": "anonymised"}
    )

    assert s1["alias_id"] is None
    assert s2["alias_id"] == "alias-xyz"


def test_apply_webhook_with_missing_study_uid_returns_none():
    """A payload without study_instance_uid is a no-op."""
    import app.worklist as wl

    result = wl.apply_webhook({"alias_id": "x", "status": "received"})
    assert result is None


def test_apply_webhook_with_unknown_status_records_last_status():
    """Unknown status leaves checkpoints alone but updates last_status."""
    import app.worklist as wl

    uid = "1.2.3.webhook.unknown"
    wl.record_upload(uid, "x.dcm", _make_dicom_bytes(uid))
    snap = wl.apply_webhook(
        {"study_instance_uid": uid, "alias_id": None,
         "org_id": "demo", "status": "totally-made-up"}
    )

    assert snap is not None
    assert snap["last_status"] == "totally-made-up"
    assert snap["checkpoints"] == {
        "sent": "none", "anon": "none", "ai": "none", "result": "none",
    }


def test_apply_webhook_for_unknown_study_creates_row():
    """A webhook for a study we never uploaded creates a lazy row."""
    import app.worklist as wl

    snap = wl.apply_webhook(
        {"study_instance_uid": "1.2.3.lazy", "alias_id": "alias-99",
         "org_id": "demo", "status": "anonymised"}
    )
    assert snap is not None
    assert snap["study_uid"] == "1.2.3.lazy"
    assert snap["alias_id"] == "alias-99"


def test_apply_webhook_forwarding_failed_marks_ai_failed():
    """forwarding_failed → AI checkpoint = failed."""
    import app.worklist as wl

    uid = "1.2.3.webhook.failed"
    wl.record_upload(uid, "x.dcm", _make_dicom_bytes(uid))
    wl.apply_webhook({"study_instance_uid": uid, "status": "anonymised", "alias_id": "a"})
    snap = wl.apply_webhook(
        {"study_instance_uid": uid, "status": "forwarding_failed", "alias_id": "a"}
    )
    assert snap["checkpoints"]["ai"] == "failed"


# ---------------------------------------------------------------------------
# apply_result
# ---------------------------------------------------------------------------

def test_apply_result_marks_ai_and_result_done():
    """SR arrival flips AI ✓ + Result ✓ and stores report text."""
    import app.worklist as wl

    uid = "1.2.3.result.basic"
    wl.record_upload(uid, "x.dcm", _make_dicom_bytes(uid))
    wl.apply_webhook({"study_instance_uid": uid, "status": "anonymised", "alias_id": "a"})

    snap = wl.apply_result(
        uid,
        report_text="No significant findings.",
        sop_class_desc="Basic Text SR",
        source_ae="AI_VENDOR",
    )

    assert snap["checkpoints"]["ai"] == "done"
    assert snap["checkpoints"]["result"] == "done"
    assert snap["report_text"] == "No significant findings."
    assert snap["report_source_ae"] == "AI_VENDOR"
    assert snap["report_sop_class"] == "Basic Text SR"
    assert snap["report_received_at"] is not None


def test_apply_result_for_unknown_study_creates_minimal_row():
    """SR arriving for a study we never uploaded creates a row with all
    upstream checkpoints marked done (it must have made it through somehow)."""
    import app.worklist as wl

    snap = wl.apply_result(
        "1.2.3.result.lazy",
        report_text="Lazy report",
        source_ae="AI_VENDOR",
    )
    assert snap["checkpoints"]["sent"] == "done"
    assert snap["checkpoints"]["anon"] == "done"
    assert snap["checkpoints"]["ai"] == "done"
    assert snap["checkpoints"]["result"] == "done"
    assert snap["report_text"] == "Lazy report"


# ---------------------------------------------------------------------------
# snapshot, get, reset
# ---------------------------------------------------------------------------

def test_snapshot_orders_newest_first():
    """snapshot() returns entries sorted by updated_at descending."""
    import app.worklist as wl

    wl.record_upload("uid-a", "a.dcm", _make_dicom_bytes("uid-a"))
    wl.record_upload("uid-b", "b.dcm", _make_dicom_bytes("uid-b"))
    # Touch uid-a after uid-b so it comes first
    wl.apply_webhook({"study_instance_uid": "uid-a", "status": "received"})

    rows = wl.snapshot()
    assert [r["study_uid"] for r in rows] == ["uid-a", "uid-b"]


def test_reset_clears_all_entries():
    """reset() empties the worklist."""
    import app.worklist as wl

    wl.record_upload("uid-z", "z.dcm", _make_dicom_bytes("uid-z"))
    assert wl.snapshot() != []
    wl.reset()
    assert wl.snapshot() == []


def test_get_returns_entry_or_none():
    import app.worklist as wl

    assert wl.get("missing") is None
    wl.record_upload("uid-g", "g.dcm", _make_dicom_bytes("uid-g"))
    snap = wl.get("uid-g")
    assert snap is not None
    assert snap["study_uid"] == "uid-g"


def test_max_entries_bounded():
    """worklist trims to MAX_ENTRIES once exceeded."""
    import app.worklist as wl

    for i in range(wl.MAX_ENTRIES + 5):
        uid = f"uid-{i:03d}"
        wl.record_upload(uid, f"{uid}.dcm", _make_dicom_bytes(uid))

    rows = wl.snapshot()
    assert len(rows) == wl.MAX_ENTRIES


# ---------------------------------------------------------------------------
# Broadcast wiring
# ---------------------------------------------------------------------------

def test_record_upload_emits_worklist_update_broadcast(reset_worklist):
    import app.worklist as wl

    fake = reset_worklist
    wl.record_upload("uid-broadcast", "x.dcm", _make_dicom_bytes("uid-broadcast"))

    assert fake.broadcast.called
    payload = fake.broadcast.call_args.args[0]
    assert payload["type"] == "worklist_update"
    assert payload["study_uid"] == "uid-broadcast"


def test_apply_webhook_emits_worklist_update_broadcast(reset_worklist):
    import app.worklist as wl

    fake = reset_worklist
    wl.apply_webhook(
        {"study_instance_uid": "uid-bcast-w", "alias_id": "a",
         "org_id": "demo", "status": "anonymised"}
    )
    assert fake.broadcast.called
    payload = fake.broadcast.call_args.args[0]
    assert payload["type"] == "worklist_update"
    assert payload["study_uid"] == "uid-bcast-w"
    assert payload["checkpoints"]["anon"] == "done"


def test_apply_result_emits_worklist_update_broadcast(reset_worklist):
    import app.worklist as wl

    fake = reset_worklist
    wl.apply_result("uid-bcast-r", report_text="rpt", source_ae="X")
    assert fake.broadcast.called
    payload = fake.broadcast.call_args.args[0]
    assert payload["type"] == "worklist_update"
    assert payload["study_uid"] == "uid-bcast-r"
    assert payload["report_text"] == "rpt"


# ---------------------------------------------------------------------------
# apply_result: report_sop_instance_uid
# ---------------------------------------------------------------------------

def test_apply_result_stores_sop_instance_uid():
    """apply_result with sop_instance_uid stores it on the snapshot."""
    import app.worklist as wl

    uid = "1.2.3.uid.store"
    snap = wl.apply_result(
        uid,
        report_text="findings",
        sop_instance_uid="1.2.840.sop.99",
    )
    assert snap["report_sop_instance_uid"] == "1.2.840.sop.99"


def test_apply_result_sop_instance_uid_defaults_to_none():
    """apply_result without sop_instance_uid leaves field as None."""
    import app.worklist as wl

    snap = wl.apply_result("1.2.3.uid.none", report_text="r")
    assert snap["report_sop_instance_uid"] is None


def test_new_entry_includes_report_sop_instance_uid_field():
    """Freshly uploaded study has report_sop_instance_uid = None in snapshot."""
    import app.worklist as wl

    uid = "1.2.3.uid.new"
    snap = wl.record_upload(uid, "x.dcm", _make_dicom_bytes(uid))
    assert "report_sop_instance_uid" in snap
    assert snap["report_sop_instance_uid"] is None
