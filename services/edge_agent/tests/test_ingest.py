"""Tests for edge_agent.ingest — recursive folder anonymise → vault → staging."""

import os

import pydicom
import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from edge_agent import keymgr
from edge_agent.ingest import Ingestor, _StudyMeta, scan_studies
from edge_agent.state import EdgeState, EdgeStatus
from edge_agent.vault import EdgeVault

ORG = "demo-org"


def _write_dicom(path, study_uid, *, patient="Doe^Jane", modality="MR", keep_phi=False):
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    file_meta.MediaStorageSOPInstanceUID = generate_uid()
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = file_meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID = study_uid
    ds.PatientName = patient
    ds.PatientID = "MRN-1"
    ds.Modality = modality
    ds.save_as(path, enforce_file_format=True)


@pytest.fixture
def env(tmp_path):
    master = keymgr.generate_master_key()
    vault = EdgeVault(str(tmp_path / "vault.db"), master)
    state = EdgeState(str(tmp_path / "state.db"))
    ingestor = Ingestor(
        org_id=ORG, vault=vault, state=state, master_key=master,
        staging_dir=str(tmp_path / "staging"),
    )
    return ingestor, vault, state, master, tmp_path


def test_scan_groups_by_study_uid(tmp_path):
    s1, s2 = generate_uid(), generate_uid()
    d = tmp_path / "in"
    (d / "sub").mkdir(parents=True)
    _write_dicom(str(d / "a.dcm"), s1)
    _write_dicom(str(d / "sub" / "b.dcm"), s1)
    _write_dicom(str(d / "c.dcm"), s2)
    (d / "notdicom.txt").write_text("hello")
    groups = scan_studies(str(d), recursive=True)
    assert set(groups) == {s1, s2}
    assert len(groups[s1]) == 2 and len(groups[s2]) == 1


def test_ingest_anonymises_vaults_and_stages(env):
    ingestor, vault, state, master, tmp_path = env
    study_uid = generate_uid()
    d = tmp_path / "in"
    d.mkdir()
    _write_dicom(str(d / "a.dcm"), study_uid)
    _write_dicom(str(d / "b.dcm"), study_uid)

    summary = ingestor.ingest_folder(str(d))
    assert summary.studies_ingested == 1
    assert summary.files_anonymised == 2

    study_key = keymgr.hmac_study_key(master, study_uid)
    row = state.get(study_key)
    assert row["status"] == EdgeStatus.ANONYMISED
    alias_id = row["alias_id"]

    # PHI is vaulted (incl. the real StudyInstanceUID) — only in the vault.
    phi = vault.lookup(ORG, alias_id)
    assert phi["PatientName"] == "Doe^Jane"
    assert phi["StudyInstanceUID"] == study_uid

    # Staged de-identified files exist and contain NO PatientName.
    staged = ingestor.staging_path(alias_id)
    files = sorted(os.listdir(staged))
    assert len(files) == 2
    ds = pydicom.dcmread(os.path.join(staged, files[0]))
    assert "PatientName" not in ds
    assert ds.StudyInstanceUID == row["alias_study_uid"]


def test_phi_gate_blocks_residual_phi(env, tmp_path):
    """If the profile keeps PatientName, the strict gate must fail the study."""
    ingestor, vault, state, master, _ = env
    # Override profile to KEEP PatientName → residual PHI survives anonymisation.
    ingestor._profile_config = {"00100010": "keep"}
    study_uid = generate_uid()
    d = tmp_path / "in2"
    d.mkdir()
    _write_dicom(str(d / "a.dcm"), study_uid, patient="Leak^Patient")

    summary = ingestor.ingest_folder(str(d))
    assert summary.studies_failed == 1
    assert summary.studies_ingested == 0
    study_key = keymgr.hmac_study_key(master, study_uid)
    assert state.get(study_key)["status"] == EdgeStatus.FAILED


def _dicom_bytes(study_uid, **kw):
    """Serialise a synthetic DICOM instance to raw bytes (no file on disk)."""
    import io
    p = io.BytesIO()
    fm = FileMetaDataset()
    fm.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    fm.MediaStorageSOPInstanceUID = generate_uid()
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=fm, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = fm.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID = study_uid
    ds.PatientName = kw.get("patient", "Doe^Jane")
    ds.PatientID = "MRN-1"
    ds.Modality = kw.get("modality", "MR")
    ds.save_as(p, enforce_file_format=True)
    return p.getvalue()


def test_ingest_study_bytes_anonymises_and_stages(env):
    """The bytes-based core lands at ANONYMISED with PHI vaulted — no files on disk."""
    ingestor, vault, state, master, _ = env
    study_uid = generate_uid()
    blobs = [_dicom_bytes(study_uid), _dicom_bytes(study_uid)]

    summary = ingestor.ingest_study_bytes(study_uid, blobs, _StudyMeta(modality="MR"))
    assert summary.studies_ingested == 1
    assert summary.files_anonymised == 2

    study_key = keymgr.hmac_study_key(master, study_uid)
    row = state.get(study_key)
    assert row["status"] == EdgeStatus.ANONYMISED
    assert row["modality"] == "MR"
    phi = vault.lookup(ORG, row["alias_id"])
    assert phi["StudyInstanceUID"] == study_uid
    assert len(os.listdir(ingestor.staging_path(row["alias_id"]))) == 2


def test_ingest_study_bytes_phi_gate_blocks(env):
    """A study whose blobs retain PHI fails the strict gate via the bytes path too."""
    ingestor, vault, state, master, _ = env
    ingestor._profile_config = {"00100010": "keep"}  # keep PatientName → residual PHI
    study_uid = generate_uid()
    summary = ingestor.ingest_study_bytes(
        study_uid, [_dicom_bytes(study_uid, patient="Leak^Patient")], _StudyMeta(),
    )
    assert summary.studies_failed == 1 and summary.studies_ingested == 0
    study_key = keymgr.hmac_study_key(master, study_uid)
    assert state.get(study_key)["status"] == EdgeStatus.FAILED


def test_ingest_study_bytes_dedup_on_resend(env):
    """A re-pushed (already-processed) study is not double-processed."""
    ingestor, vault, state, master, _ = env
    study_uid = generate_uid()
    blobs = [_dicom_bytes(study_uid)]
    ingestor.ingest_study_bytes(study_uid, blobs, _StudyMeta())
    again = ingestor.ingest_study_bytes(study_uid, [_dicom_bytes(study_uid)], _StudyMeta())
    assert again.studies_ingested == 0 and again.studies_skipped == 1


def test_reingest_reuses_alias_and_skips(env, tmp_path):
    ingestor, vault, state, master, _ = env
    study_uid = generate_uid()
    d = tmp_path / "in3"
    d.mkdir()
    _write_dicom(str(d / "a.dcm"), study_uid)

    s1 = ingestor.ingest_folder(str(d))
    study_key = keymgr.hmac_study_key(master, study_uid)
    alias_first = state.get(study_key)["alias_id"]
    assert s1.studies_ingested == 1

    # Re-run: study already anonymised → skipped, alias unchanged.
    s2 = ingestor.ingest_folder(str(d))
    assert s2.studies_ingested == 0
    assert s2.studies_skipped == 1
    assert state.get(study_key)["alias_id"] == alias_first
