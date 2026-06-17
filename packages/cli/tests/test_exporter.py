"""exporter: study selection/filtering, zip unpacking, download routing, run_export."""

import io
import zipfile

import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from radiantshield_cli import exporter
from radiantshield_cli.config import load_config

_CT = "1.2.840.10008.5.1.4.1.1.2"


def _dcm_bytes(study_uid="1.2.3"):
    fm = FileMetaDataset()
    fm.MediaStorageSOPClassUID = _CT
    fm.MediaStorageSOPInstanceUID = generate_uid()
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("x", {}, file_meta=fm, preamble=b"\0" * 128)
    ds.StudyInstanceUID = study_uid
    ds.SOPClassUID = _CT
    ds.SOPInstanceUID = fm.MediaStorageSOPInstanceUID
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


# ── _select_studies ───────────────────────────────────────────────────────────

class _SelGW:
    def __init__(self, studies):
        self.studies = studies

    def iter_studies(self, status=None):
        for s in self.studies:
            yield s  # filtering-under-test happens in _select_studies


def test_select_filters_status_alias_and_since():
    studies = [
        {"alias_id": "a", "status": "anonymised", "created_at": "2026-06-05"},
        {"alias_id": "b", "status": "receiving", "created_at": "2026-06-05"},   # not exportable
        {"alias_id": None, "status": "restored", "created_at": "2026-06-05"},   # no alias yet
        {"alias_id": "d", "status": "restored", "created_at": "2026-05-01"},    # before cutoff
    ]
    sel = exporter._select_studies(_SelGW(studies), status=None, since="2026-06-01")
    assert {s["alias_id"] for s in sel} == {"a"}


def test_select_explicit_status():
    studies = [
        {"alias_id": "a", "status": "restored", "created_at": "2026-06-05"},
        {"alias_id": "b", "status": "anonymised", "created_at": "2026-06-05"},
    ]
    sel = exporter._select_studies(_SelGW(studies), status="restored", since=None)
    assert {s["alias_id"] for s in sel} == {"a"}


# ── _unzip_dicom ──────────────────────────────────────────────────────────────

def test_unzip_returns_only_dicom(tmp_path):
    zpath = tmp_path / "r.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("scan.dcm", _dcm_bytes("9.9.9"))
        z.writestr("note.txt", "not dicom")
    out = exporter._unzip_dicom(zpath)
    assert len(out) == 1
    assert str(out[0].StudyInstanceUID) == "9.9.9"


# ── _download_zip routing ─────────────────────────────────────────────────────

class _Rec:
    def __init__(self):
        self.calls = []

    def download_restored(self, alias, dest):
        self.calls.append(("restored", alias))
        return 1

    def download_anonymised(self, alias, dest):
        self.calls.append(("anonymised", alias))
        return 1


def test_download_zip_picks_endpoint_by_status(tmp_path):
    rec = _Rec()
    exporter._download_zip(rec, "a", "restored", tmp_path / "a.zip")
    exporter._download_zip(rec, "b", "anonymised", tmp_path / "b.zip")
    exporter._download_zip(rec, "c", "ai_result_delivered", tmp_path / "c.zip")
    assert rec.calls == [("restored", "a"), ("anonymised", "b"), ("anonymised", "c")]


# ── run_export (download mode) ────────────────────────────────────────────────

class _FakeGW:
    studies: list = []

    def __init__(self, cfg):
        pass

    def iter_studies(self, status=None):
        for s in _FakeGW.studies:
            yield s

    def download_anonymised(self, alias, dest):
        with open(dest, "wb") as fh:
            fh.write(b"zip-bytes")
        return 9

    def download_restored(self, alias, dest):
        return self.download_anonymised(alias, dest)

    def close(self):
        pass


def test_run_export_download_writes_files(monkeypatch, rs_home, tmp_path):
    _FakeGW.studies = [
        {"alias_id": "a1", "status": "anonymised", "created_at": "2026-06-05"},
        {"alias_id": "a2", "status": "anonymised", "created_at": "2026-06-05"},
    ]
    monkeypatch.setattr(exporter, "GatewayClient", _FakeGW)
    out = tmp_path / "out"
    summary = exporter.run_export(
        load_config(), job_id="e1", mode="download", out_dir=out,
    )
    assert summary.confirmed == 2 and summary.failed == 0
    assert (out / "a1.zip").is_file() and (out / "a2.zip").is_file()


def test_run_export_resume_skips_confirmed(monkeypatch, rs_home, tmp_path):
    _FakeGW.studies = [{"alias_id": "a1", "status": "anonymised", "created_at": "2026-06-05"}]
    monkeypatch.setattr(exporter, "GatewayClient", _FakeGW)
    out = tmp_path / "out"
    cfg = load_config()
    exporter.run_export(cfg, job_id="e2", mode="download", out_dir=out)
    again = exporter.run_export(cfg, job_id="e2", mode="download", out_dir=out, resume=True)
    assert again.confirmed == 0          # nothing new to do
    assert again.skipped_confirmed == 1  # already done last run


def test_run_export_to_pacs_requires_pacs_config(monkeypatch, rs_home):
    monkeypatch.setattr(exporter, "GatewayClient", _FakeGW)
    with pytest.raises(ValueError, match="PACS"):
        exporter.run_export(load_config(), job_id="e3", mode="to-pacs")


def test_run_export_rejects_unknown_mode(rs_home):
    with pytest.raises(ValueError, match="mode"):
        exporter.run_export(load_config(), job_id="e4", mode="sideways")
