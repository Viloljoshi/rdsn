"""Importer discovery: grouping by study, DICOMDIR + junk skipping, zip, resume."""

import zipfile

from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from radiantshield_cli.config import load_config
from radiantshield_cli.importer import _load_dataset, discover, run_import

_CT_SOP_CLASS = "1.2.840.10008.5.1.4.1.1.2"
_DICOMDIR_SOP_CLASS = "1.2.840.10008.1.3.10"


def _write_dcm(path, *, study_uid, sop_class=_CT_SOP_CLASS):
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = sop_class
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(str(path), {}, file_meta=meta, preamble=b"\0" * 128)
    ds.StudyInstanceUID = study_uid
    ds.SeriesInstanceUID = generate_uid()
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.SOPClassUID = sop_class
    ds.PatientName = "Test^Patient"
    ds.save_as(str(path), enforce_file_format=True)


def test_groups_files_by_study(tmp_path):
    s1, s2 = generate_uid(), generate_uid()
    _write_dcm(tmp_path / "a.dcm", study_uid=s1)
    _write_dcm(tmp_path / "b.dcm", study_uid=s1)
    _write_dcm(tmp_path / "c.dcm", study_uid=s2)

    disc = discover(tmp_path)
    assert disc.total_files == 3
    assert set(disc.studies.keys()) == {s1, s2}
    assert len(disc.studies[s1]) == 2
    assert len(disc.studies[s2]) == 1


def test_skips_dicomdir_index_and_junk(tmp_path):
    s1 = generate_uid()
    _write_dcm(tmp_path / "img.dcm", study_uid=s1)
    _write_dcm(tmp_path / "DICOMDIR", study_uid=generate_uid(), sop_class=_DICOMDIR_SOP_CLASS)
    (tmp_path / "notes.txt").write_text("not dicom")

    disc = discover(tmp_path)
    assert set(disc.studies.keys()) == {s1}
    assert disc.skipped >= 1  # the .txt file


def test_single_file_source(tmp_path):
    s1 = generate_uid()
    f = tmp_path / "only.dcm"
    _write_dcm(f, study_uid=s1)
    disc = discover(f)
    assert list(disc.studies.keys()) == [s1]


def test_dry_run_records_manifest_without_sending(tmp_path, rs_home):
    s1 = generate_uid()
    _write_dcm(tmp_path / "a.dcm", study_uid=s1)
    cfg = load_config()
    summary = run_import(cfg, job_id="dry1", source=tmp_path, dry_run=True)
    assert summary.studies_total == 1
    assert summary.confirmed == 0
    # Manifest exists and can be resumed.
    assert (cfg.jobs_dir / "dry1" / "manifest.jsonl").is_file()


def _make_zip(zip_path, members: dict):
    """members: {arcname: study_uid} → writes DICOM files into a zip."""
    with zipfile.ZipFile(zip_path, "w") as zf:
        for arcname, study_uid in members.items():
            tmp = zip_path.parent / f"_stage_{generate_uid()}.dcm"
            _write_dcm(tmp, study_uid=study_uid)
            zf.write(tmp, arcname=arcname)
            tmp.unlink()


def test_discovers_dicom_inside_zip(tmp_path):
    s1 = generate_uid()
    _make_zip(tmp_path / "studies.zip", {"a.dcm": s1, "nested/b.dcm": s1})
    disc = discover(tmp_path / "studies.zip")
    assert disc.total_files == 2
    assert list(disc.studies.keys()) == [s1]
    # refs point at the zip + member (resume-safe, no temp extraction)
    refs = disc.studies[s1]
    assert all(r["zip"].endswith("studies.zip") and "member" in r for r in refs)


def test_mixes_loose_files_and_zip_into_same_study(tmp_path):
    s1 = generate_uid()
    _write_dcm(tmp_path / "loose.dcm", study_uid=s1)
    _make_zip(tmp_path / "more.zip", {"z.dcm": s1})
    disc = discover(tmp_path)
    assert disc.total_files == 2
    assert list(disc.studies.keys()) == [s1]  # grouped together by StudyInstanceUID


def test_zip_skips_non_dicom_members(tmp_path):
    s1 = generate_uid()
    zpath = tmp_path / "mixed.zip"
    _make_zip(zpath, {"img.dcm": s1})
    with zipfile.ZipFile(zpath, "a") as zf:
        zf.writestr("readme.txt", "not dicom")
    disc = discover(zpath)
    assert disc.total_files == 1
    assert disc.skipped >= 1


def test_load_dataset_reads_zip_member(tmp_path):
    s1 = generate_uid()
    _make_zip(tmp_path / "s.zip", {"a.dcm": s1})
    disc = discover(tmp_path / "s.zip")
    ref = disc.studies[s1][0]
    ds = _load_dataset(ref)  # full read for the send path
    assert str(ds.StudyInstanceUID) == s1
