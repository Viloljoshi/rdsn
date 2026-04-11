"""Tests for app.queue — study-level grouping, worker, and broadcast.

C-STORE network calls are mocked; state transitions and broadcast payloads
are verified without hitting a real DICOM SCP.
"""

import io
import time
from unittest.mock import MagicMock, call, patch

import pydicom
import pydicom.uid
import pytest
from pydicom.dataset import Dataset, FileMetaDataset


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_dicom_bytes(
    study_uid: str,
    sop_uid: str = "1.2.840.10008.5.1.4.1.1.2",
    patient_name: str | None = None,
) -> bytes:
    """Build a minimal valid in-memory DICOM dataset and return its raw bytes."""
    ds = Dataset()
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID = sop_uid
    ds.file_meta.MediaStorageSOPInstanceUID = pydicom.uid.generate_uid()
    ds.file_meta.TransferSyntaxUID = "1.2.840.10008.1.2.1"  # Explicit VR Little Endian

    ds.SOPClassUID = sop_uid
    ds.SOPInstanceUID = pydicom.uid.generate_uid()
    ds.StudyInstanceUID = study_uid
    if patient_name is not None:
        ds.PatientName = patient_name

    buf = io.BytesIO()
    pydicom.dcmwrite(buf, ds, write_like_original=False)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def reset_queue():
    """Clear all queue state between tests and patch the events module."""
    import app.queue as q

    # Reset mutable state
    q._studies.clear()
    q._pending_studies.clear()

    # Patch the module-level _events_module reference so broadcast calls are
    # captured without requiring the real events module to exist.
    fake_events = MagicMock()
    original = q._events_module
    q._events_module = fake_events
    yield fake_events
    # Restore
    q._events_module = original
    q._studies.clear()
    q._pending_studies.clear()


# ---------------------------------------------------------------------------
# Test 1 — three files, same StudyInstanceUID → 1 entry with files_total=3
# ---------------------------------------------------------------------------

def test_same_study_uid_groups_into_one_entry():
    """Three files sharing a StudyInstanceUID produce exactly one queue entry."""
    import app.queue as q

    uid = "1.2.3.4.5.6"
    raw1 = _make_dicom_bytes(uid, patient_name="Smith^John")
    raw2 = _make_dicom_bytes(uid)
    raw3 = _make_dicom_bytes(uid)

    q.add_study_file("a.dcm", raw1)
    q.add_study_file("b.dcm", raw2)
    q.add_study_file("c.dcm", raw3)

    items = q.get_status()
    assert len(items) == 1
    assert items[0]["study_uid"] == uid
    assert items[0]["files_total"] == 3
    assert items[0]["status"] == "queued"
    assert "files" not in items[0], "get_status() must not expose raw bytes"


# ---------------------------------------------------------------------------
# Test 2 — two different StudyInstanceUIDs → 2 entries
# ---------------------------------------------------------------------------

def test_different_study_uids_produce_two_entries():
    """Files with distinct StudyInstanceUIDs create separate queue entries."""
    import app.queue as q

    uid_a = "1.2.3.100"
    uid_b = "1.2.3.200"

    q.add_study_file("a.dcm", _make_dicom_bytes(uid_a))
    q.add_study_file("b.dcm", _make_dicom_bytes(uid_b))

    items = q.get_status()
    assert len(items) == 2
    uids = {i["study_uid"] for i in items}
    assert uid_a in uids
    assert uid_b in uids


# ---------------------------------------------------------------------------
# Test 3 — late arrival increments files_total, no duplicate in pending queue
# ---------------------------------------------------------------------------

def test_late_arrival_increments_files_total_without_duplicate_pending():
    """Adding a file while the study is queued increments files_total only."""
    import app.queue as q

    uid = "1.2.3.999"
    q.add_study_file("x.dcm", _make_dicom_bytes(uid))

    # Ensure the study is still queued (worker thread won't pick it up during test)
    assert q._studies[uid]["status"] == "queued"
    initial_pending_count = q._pending_studies.count(uid)
    assert initial_pending_count == 1

    q.add_study_file("y.dcm", _make_dicom_bytes(uid))

    assert q._studies[uid]["files_total"] == 2
    assert q._pending_studies.count(uid) == 1, "must not re-enqueue the study"


# ---------------------------------------------------------------------------
# Test 4 — non-DICOM bytes → fallback study_uid starts with "file:", no crash
# ---------------------------------------------------------------------------

def test_fallback_for_non_dicom_bytes():
    """Non-DICOM data creates a 'file:' entry with status queued and doesn't crash."""
    import app.queue as q

    returned_uid = q.add_study_file("garbage.dcm", b"not dicom at all")

    assert returned_uid.startswith("file:")
    items = q.get_status()
    assert len(items) == 1
    assert items[0]["status"] == "queued"
    assert items[0]["study_uid"].startswith("file:")


# ---------------------------------------------------------------------------
# Test 5 — worker sends all files in one association (send_c_store called N times)
# ---------------------------------------------------------------------------

def test_worker_sends_all_files_in_one_association():
    """Worker calls assoc.send_c_store exactly once per file, in one association."""
    import app.queue as q

    uid = "1.2.3.worker.test"
    raw1 = _make_dicom_bytes(uid)
    raw2 = _make_dicom_bytes(uid)

    fake_status = MagicMock()
    fake_status.Status = 0x0000

    fake_assoc = MagicMock()
    fake_assoc.is_established = True
    fake_assoc.send_c_store.return_value = fake_status

    fake_ae = MagicMock()
    fake_ae.associate.return_value = fake_assoc

    with patch("app.queue.AE", return_value=fake_ae), \
         patch("app.queue.config.DICOM_SCP_HOST", "localhost"), \
         patch("app.queue.config.DICOM_SCP_PORT", 11112), \
         patch("app.queue.config.DICOM_AE_TITLE", "TEST_SCP"):
        q.add_study_file("a.dcm", raw1)
        q.add_study_file("b.dcm", raw2)
        q._send_study(uid)

    assert fake_assoc.send_c_store.call_count == 2
    # Association opened exactly once
    fake_ae.associate.assert_called_once()
    # Released exactly once
    fake_assoc.release.assert_called_once()

    assert q._studies[uid]["status"] == "done"


# ---------------------------------------------------------------------------
# Test 6 — non-0x0000 C-STORE status → study status=failed, error set
# ---------------------------------------------------------------------------

def test_worker_marks_failed_on_nonzero_cstore_status():
    """A non-0x0000 C-STORE response sets study status to 'failed' with error."""
    import app.queue as q

    uid = "1.2.3.fail.test"
    raw = _make_dicom_bytes(uid)

    fake_status = MagicMock()
    fake_status.Status = 0xA700  # Out of resources

    fake_assoc = MagicMock()
    fake_assoc.is_established = True
    fake_assoc.send_c_store.return_value = fake_status

    fake_ae = MagicMock()
    fake_ae.associate.return_value = fake_assoc

    with patch("app.queue.AE", return_value=fake_ae), \
         patch("app.queue.config.DICOM_SCP_HOST", "localhost"), \
         patch("app.queue.config.DICOM_SCP_PORT", 11112), \
         patch("app.queue.config.DICOM_AE_TITLE", "TEST_SCP"):
        q.add_study_file("fail.dcm", raw)
        q._send_study(uid)

    assert q._studies[uid]["status"] == "failed"
    assert q._studies[uid]["error"] is not None
    assert "0xA700" in q._studies[uid]["error"]


# ---------------------------------------------------------------------------
# Test 7 — events.broadcast called on status transitions
# ---------------------------------------------------------------------------

def test_broadcast_called_on_status_transitions(reset_queue):
    """broadcast() is called with correct type and study_uid on each status change."""
    import app.queue as q

    fake_events = reset_queue  # the autouse fixture yields the fake events mock

    uid = "1.2.3.broadcast.test"
    raw = _make_dicom_bytes(uid, patient_name="Doe^Jane")

    fake_status = MagicMock()
    fake_status.Status = 0x0000

    fake_assoc = MagicMock()
    fake_assoc.is_established = True
    fake_assoc.send_c_store.return_value = fake_status

    fake_ae = MagicMock()
    fake_ae.associate.return_value = fake_assoc

    with patch("app.queue.AE", return_value=fake_ae), \
         patch("app.queue.config.DICOM_SCP_HOST", "localhost"), \
         patch("app.queue.config.DICOM_SCP_PORT", 11112), \
         patch("app.queue.config.DICOM_AE_TITLE", "TEST_SCP"):
        q.add_study_file("scan.dcm", raw)
        q._send_study(uid)

    broadcast_calls = fake_events.broadcast.call_args_list
    assert len(broadcast_calls) >= 2, "Expected at least 2 broadcast calls (queued + done/failed)"

    payloads = [c.args[0] for c in broadcast_calls]

    # All payloads carry the correct type and study_uid
    for payload in payloads:
        assert payload["type"] == "queue_update"
        assert payload["study_uid"] == uid

    statuses = [p["status"] for p in payloads]
    assert "queued" in statuses
    assert "done" in statuses


# ---------------------------------------------------------------------------
# Test 8 — batch: same StudyInstanceUID → 1 entry with correct files_total
# ---------------------------------------------------------------------------

def test_batch_same_study_uid_groups_into_one_entry():
    """Batch of 5 files with same StudyInstanceUID produces 1 entry."""
    import app.queue as q

    uid = "1.2.3.batch.same"
    files = [("f{}.dcm".format(i), _make_dicom_bytes(uid)) for i in range(5)]

    queued = q.add_study_files_batch(files)

    assert queued == 5
    items = q.get_status()
    assert len(items) == 1
    assert items[0]["study_uid"] == uid
    assert items[0]["files_total"] == 5
    assert items[0]["status"] == "queued"
    assert q._pending_studies.count(uid) == 1


# ---------------------------------------------------------------------------
# Test 9 — batch: 2 different StudyInstanceUIDs → 2 entries
# ---------------------------------------------------------------------------

def test_batch_different_study_uids_produce_two_entries():
    """Batch of 3 files spanning 2 StudyInstanceUIDs creates two entries."""
    import app.queue as q

    uid_a = "1.2.3.batch.a"
    uid_b = "1.2.3.batch.b"
    files = [
        ("a1.dcm", _make_dicom_bytes(uid_a)),
        ("b1.dcm", _make_dicom_bytes(uid_b)),
        ("a2.dcm", _make_dicom_bytes(uid_a)),
    ]

    queued = q.add_study_files_batch(files)

    assert queued == 3
    items = q.get_status()
    assert len(items) == 2
    uids = {i["study_uid"] for i in items}
    assert uid_a in uids
    assert uid_b in uids
    # Each study appears once in pending
    assert q._pending_studies.count(uid_a) == 1
    assert q._pending_studies.count(uid_b) == 1


# ---------------------------------------------------------------------------
# Test 10 — batch: empty list → returns 0
# ---------------------------------------------------------------------------

def test_batch_empty_returns_zero():
    """Empty batch returns 0 and creates no entries."""
    import app.queue as q

    queued = q.add_study_files_batch([])

    assert queued == 0
    assert q.get_status() == []


# ---------------------------------------------------------------------------
# Test 11 — batch: non-DICOM files get file: prefix UIDs
# ---------------------------------------------------------------------------

def test_batch_non_dicom_files_get_fallback_uids():
    """Non-parseable files in a batch get file:{name} study UIDs."""
    import app.queue as q

    uid = "1.2.3.batch.mixed"
    files = [
        ("real.dcm", _make_dicom_bytes(uid)),
        ("garbage.txt", b"not dicom"),
        ("also_bad.ima", b"still not dicom"),
    ]

    queued = q.add_study_files_batch(files)

    assert queued == 3
    items = q.get_status()
    uids = {i["study_uid"] for i in items}
    assert uid in uids
    assert "file:garbage.txt" in uids
    assert "file:also_bad.ima" in uids


# ---------------------------------------------------------------------------
# Test 12 — batch: worker cannot see partial batch (lock guarantee)
# ---------------------------------------------------------------------------

def test_batch_atomic_insertion():
    """After add_study_files_batch returns, the pending study has all files."""
    import app.queue as q

    uid = "1.2.3.batch.atomic"
    files = [("f{}.dcm".format(i), _make_dicom_bytes(uid)) for i in range(10)]

    q.add_study_files_batch(files)

    # Verify all files are in the entry before worker could pick it up
    with q._lock:
        entry = q._studies[uid]
        assert entry["files_total"] == 10
        assert len(entry["files"]) == 10
        assert entry["status"] == "queued"
        assert q._pending_studies.count(uid) == 1
