"""Tests for edge_agent.scp — the inbound C-STORE SCP receiver (handler-level).

No real network port is bound: handle_store / handle_echo / sweep are exercised
directly with synthetic pynetdicom-style events.
"""

import os
from types import SimpleNamespace

import pytest
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from edge_agent import keymgr
from edge_agent.ingest import Ingestor
from edge_agent.scp import STATUS_CANNOT_UNDERSTAND, STATUS_OUT_OF_RESOURCES, STATUS_SUCCESS, EdgeStoreSCP
from edge_agent.settings import EdgeSettings
from edge_agent.state import EdgeState, EdgeStatus
from edge_agent.vault import EdgeVault

ORG = "demo-org"


def _make_event(study_uid, *, ae="PACS1", patient="Doe^Jane", modality="MR",
                rows=4, cols=4, sop_uid=None, study_override=None):
    fm = FileMetaDataset()
    fm.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    fm.MediaStorageSOPInstanceUID = sop_uid or generate_uid()
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = Dataset()
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = fm.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID = study_override if study_override is not None else study_uid
    ds.PatientName = patient
    ds.PatientID = "MRN-1"
    ds.Modality = modality
    if rows:
        ds.Rows = rows
        ds.Columns = cols
    ae_title = ae.encode("ascii") if isinstance(ae, str) else ae
    assoc = SimpleNamespace(requestor=SimpleNamespace(ae_title=ae_title))
    return SimpleNamespace(dataset=ds, file_meta=fm, assoc=assoc)


@pytest.fixture
def scp(tmp_path):
    master = keymgr.generate_master_key()
    vault = EdgeVault(str(tmp_path / "vault.db"), master)
    state = EdgeState(str(tmp_path / "state.db"))
    ingestor = Ingestor(
        org_id=ORG, vault=vault, state=state, master_key=master,
        staging_dir=str(tmp_path / "staging"),
    )
    settings = EdgeSettings(
        allowed_calling_aes=["PACS1", "MODALITY_X"],
        scp_incoming_dir=str(tmp_path / "incoming"),
        scp_idle_threshold_seconds=0,   # immediately claimable in sweep
        scp_max_file_mb=50,
        scp_max_decoded_file_mb=300,
        scp_max_pending_studies=100,
        scp_max_staged_mb=20000,
    )
    receiver = EdgeStoreSCP(settings=settings, ingestor=ingestor, state=state)
    return receiver, state, vault, master, settings


def test_echo_open_to_any_caller(scp):
    receiver = scp[0]
    assert receiver.handle_echo(_make_event(generate_uid(), ae="ANYONE")) == STATUS_SUCCESS


def test_allowlisted_store_stages_and_sweep_flushes(scp):
    receiver, state, vault, master, settings = scp
    study_uid = generate_uid()

    assert receiver.handle_store(_make_event(study_uid, ae="PACS1")) == STATUS_SUCCESS
    assert receiver.handle_store(_make_event(study_uid, ae="PACS1")) == STATUS_SUCCESS
    # Two instances staged under the one study.
    assert state.scp_pending_count() == 1

    receiver.sweep()

    study_key = keymgr.hmac_study_key(master, study_uid)
    row = state.get(study_key)
    assert row["status"] == EdgeStatus.ANONYMISED
    phi = vault.lookup(ORG, row["alias_id"])
    assert phi["StudyInstanceUID"] == study_uid
    # Incoming dir purged + tracking row gone after a clean flush.
    assert state.scp_pending_count() == 0
    assert not os.listdir(settings.scp_incoming_dir)


def test_unauthorised_ae_rejected_and_counted(scp):
    receiver, state, *_ = scp
    assert receiver.handle_store(_make_event(generate_uid(), ae="EVIL")) == STATUS_OUT_OF_RESOURCES
    assert state.scp_pending_count() == 0          # nothing staged
    assert receiver.stats()["rejections"]["EVIL"] == 1


def test_calling_ae_decode_strip_parity(scp):
    """A space-padded AE title (as PACS send) still matches the allowlist."""
    receiver, state, *_ = scp
    padded = b"PACS1           "  # 16-char AE field, space padded
    assert receiver.handle_store(_make_event(generate_uid(), ae=padded)) == STATUS_SUCCESS
    assert state.scp_pending_count() == 1


def test_invalid_study_uid_rejected(scp):
    receiver, state, *_ = scp
    ev = _make_event(generate_uid(), ae="PACS1", study_override="../../etc/passwd")
    assert receiver.handle_store(ev) == STATUS_CANNOT_UNDERSTAND
    assert state.scp_pending_count() == 0


def test_oversized_encoded_rejected(scp):
    receiver, state, vault, master, settings = scp
    settings.scp_max_file_mb = 0  # any non-empty instance exceeds 0 bytes
    assert receiver.handle_store(_make_event(generate_uid(), ae="PACS1")) == STATUS_OUT_OF_RESOURCES
    assert state.scp_pending_count() == 0


def test_decompression_bomb_rejected(scp):
    receiver, state, *_ = scp
    # 100k × 100k raster estimate ≫ 300 MB decoded cap, rejected without decoding.
    ev = _make_event(generate_uid(), ae="PACS1", rows=100000, cols=100000)
    assert receiver.handle_store(ev) == STATUS_OUT_OF_RESOURCES
    assert state.scp_pending_count() == 0


def test_backpressure_when_over_pending_cap(scp):
    receiver, state, vault, master, settings = scp
    settings.scp_max_pending_studies = 1
    assert receiver.handle_store(_make_event(generate_uid(), ae="PACS1")) == STATUS_SUCCESS
    # Second distinct study would exceed the pending ceiling → refused.
    assert receiver.handle_store(_make_event(generate_uid(), ae="PACS1")) == STATUS_OUT_OF_RESOURCES
    assert receiver.stats()["backpressure"] == 1


def test_split_across_two_associations_is_one_study(scp):
    """Instances from two different associations, gap < threshold → one study."""
    receiver, state, vault, master, settings = scp
    study_uid = generate_uid()
    # Two separate associations (distinct assoc objects), same study UID.
    receiver.handle_store(_make_event(study_uid, ae="PACS1"))
    receiver.handle_store(_make_event(study_uid, ae="MODALITY_X"))
    assert state.scp_pending_count() == 1

    receiver.sweep()
    study_key = keymgr.hmac_study_key(master, study_uid)
    row = state.get(study_key)
    assert row["status"] == EdgeStatus.ANONYMISED
    assert row["file_count"] == 2  # both instances reassembled into one study


def test_cas_claim_single_winner(scp):
    receiver, state, *_ = scp
    study_uid = generate_uid()
    receiver.handle_store(_make_event(study_uid, ae="PACS1"))
    assert state.scp_claim(study_uid) is True
    assert state.scp_claim(study_uid) is False  # already claimed


def test_late_after_flush_not_silently_dropped(scp):
    receiver, state, *_ = scp
    study_uid = generate_uid()
    receiver.handle_store(_make_event(study_uid, ae="PACS1"))
    state.scp_claim(study_uid)  # simulate sweep claiming (status='claimed', not yet deleted)

    # A late instance for the now-claimed study: accepted but NOT staged, counted.
    ev = _make_event(study_uid, ae="PACS1")
    assert receiver.handle_store(ev) == STATUS_SUCCESS
    assert receiver.stats()["late_after_flush"] == 1


def test_resend_after_flush_dedups_downstream(scp):
    """A study re-pushed after a complete flush is not double-processed."""
    receiver, state, vault, master, settings = scp
    study_uid = generate_uid()
    receiver.handle_store(_make_event(study_uid, ae="PACS1"))
    receiver.sweep()  # flush → ANONYMISED, tracking row deleted

    # Re-push the same study: fresh tracking row, re-staged, swept again.
    receiver.handle_store(_make_event(study_uid, ae="PACS1"))
    receiver.sweep()
    study_key = keymgr.hmac_study_key(master, study_uid)
    # Still a single anonymised study; register_study idempotency prevented reprocessing.
    assert state.get(study_key)["status"] == EdgeStatus.ANONYMISED
    assert state.scp_pending_count() == 0


def test_orphan_recovery_resets_claimed(scp):
    receiver, state, *_ = scp
    study_uid = generate_uid()
    receiver.handle_store(_make_event(study_uid, ae="PACS1"))
    state.scp_claim(study_uid)  # crash mid-flush leaves it 'claimed'
    state.recover_orphans()
    # Reset to 'receiving' so the next sweep re-claims it.
    assert state.scp_pending_count() == 1
