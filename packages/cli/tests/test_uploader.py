"""Uploader: clean study uploads + reports; residual-PHI study is never uploaded."""

import io
import zipfile
import tempfile
from pathlib import Path

from radiantshield_cli import uploader
from radiantshield_cli.pipeline import StudyResult


class _FakeClient:
    def __init__(self):
        self.uploaded = []
        self.statuses = []

    def upload_anonymised(self, alias_id, zip_path):
        with open(zip_path, "rb") as fh:
            self.uploaded.append((alias_id, fh.read()))
        return {"files_stored": 1}

    def report_status(self, event):
        self.statuses.append(event)
        return {"status": event["status"]}


def _result(tmp_path: Path, clean=True) -> StudyResult:
    """Build a StudyResult whose files are real on-disk paths."""
    f1 = tmp_path / "img1.dcm"
    f2 = tmp_path / "img2.dcm"
    f1.write_bytes(b"DICMDATA1")
    f2.write_bytes(b"DICMDATA2")
    return StudyResult(
        alias_id="a1", org_id="demo", alias_study_uid="1.2.3",
        files=[("img1.dcm", f1), ("img2.dcm", f2)],
        anon_dir=tmp_path,
        sha256_anonymised="hash", phi_violations=[] if clean else ["PatientName"],
        file_count=2, modality="CT",
    )


def test_clean_study_uploads_then_reports(tmp_path):
    c = _FakeClient()
    uploader.upload_study(c, _result(tmp_path, clean=True))
    assert len(c.uploaded) == 1
    assert c.uploaded[0][0] == "a1"
    # Verify the uploaded bytes are a valid ZIP containing the right files.
    with zipfile.ZipFile(io.BytesIO(c.uploaded[0][1])) as zf:
        assert set(zf.namelist()) == {"img1.dcm", "img2.dcm"}
    assert c.statuses[-1]["status"] == "anonymised"
    assert c.statuses[-1]["alias_study_uid"] == "1.2.3"
    assert c.statuses[-1]["files_received"] == 2


def test_residual_phi_is_never_uploaded(tmp_path):
    c = _FakeClient()
    uploader.upload_study(c, _result(tmp_path, clean=False))
    assert c.uploaded == []                       # files with PHI NEVER leave
    assert c.statuses[-1]["status"] == "blocked"  # status-only event


def test_build_zip_contains_all_files(tmp_path):
    res = _result(tmp_path, clean=True)
    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
        zip_path = Path(tmp.name)
    try:
        uploader.build_zip(res, zip_path)
        with zipfile.ZipFile(zip_path) as zf:
            assert set(zf.namelist()) == {"img1.dcm", "img2.dcm"}
            assert zf.read("img1.dcm") == b"DICMDATA1"
    finally:
        zip_path.unlink(missing_ok=True)
