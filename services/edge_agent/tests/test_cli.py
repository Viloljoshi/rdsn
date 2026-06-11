"""Tests for the radiantshield CLI — focused on the standalone `anonymize` command."""


import pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid
from typer.testing import CliRunner

from edge_agent import cli

runner = CliRunner()


def _write_dicom(path, study_uid):
    fm = FileMetaDataset()
    fm.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    fm.MediaStorageSOPInstanceUID = generate_uid()
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=fm, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = fm.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID = study_uid
    ds.PatientName = "Doe^Jane"
    ds.PatientID = "MRN-1"
    ds.Modality = "MR"
    ds.save_as(path, enforce_file_format=True)


def test_anonymize_with_flags(tmp_path, monkeypatch):
    # Isolate the vault/key home to tmp.
    monkeypatch.setattr(cli, "_ANON_HOME", str(tmp_path / "home"))
    indir = tmp_path / "in"
    indir.mkdir()
    _write_dicom(str(indir / "a.dcm"), generate_uid())
    outdir = tmp_path / "out"

    result = runner.invoke(cli.app, ["anonymize", "--in", str(indir), "--out", str(outdir)])
    assert result.exit_code == 0, result.output
    assert "1 studies / 1 files de-identified" in result.output

    written = list(outdir.rglob("*.dcm"))
    assert len(written) == 1
    ds = pydicom.dcmread(str(written[0]))
    assert "PatientName" not in ds       # de-identified
    assert (0x0009, 0x0010) in ds        # alias private block present


def test_anonymize_interactive_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_ANON_HOME", str(tmp_path / "home"))
    indir = tmp_path / "in"
    indir.mkdir()
    _write_dicom(str(indir / "a.dcm"), generate_uid())
    outdir = tmp_path / "out"

    # Two prompts: input folder, then output folder.
    result = runner.invoke(cli.app, ["anonymize"], input=f"{indir}\n{outdir}\n")
    assert result.exit_code == 0, result.output
    assert list(outdir.rglob("*.dcm"))


def test_anonymize_bad_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_ANON_HOME", str(tmp_path / "home"))
    result = runner.invoke(cli.app, ["anonymize", "--in", str(tmp_path / "nope"), "--out", str(tmp_path / "o")])
    assert result.exit_code == 1
    assert "not a folder" in result.output


def test_vault_show_decrypts(tmp_path, monkeypatch):
    """vault-show prints the decrypted PHI for anonymised studies."""
    monkeypatch.setattr(cli, "_ANON_HOME", str(tmp_path / "home"))
    indir = tmp_path / "in"
    indir.mkdir()
    _write_dicom(str(indir / "a.dcm"), generate_uid())
    runner.invoke(cli.app, ["anonymize", "--in", str(indir), "--out", str(tmp_path / "out")])

    result = runner.invoke(cli.app, ["vault-show"])
    assert result.exit_code == 0, result.output
    assert "Doe^Jane" in result.output and "MRN-1" in result.output


def test_vault_show_no_vault(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_ANON_HOME", str(tmp_path / "empty"))
    result = runner.invoke(cli.app, ["vault-show"])
    assert result.exit_code == 1
    assert "no vault" in result.output
