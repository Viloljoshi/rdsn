"""Canonical tests for shared.reidentify (promoted from result_engine)."""

import io

import pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from shared.reidentify import reidentify_dicom


def _make_deid_dicom() -> bytes:
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.88.11"  # Basic Text SR
    file_meta.MediaStorageSOPInstanceUID = generate_uid()
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.88.11"
    ds.SOPInstanceUID = file_meta.MediaStorageSOPInstanceUID
    ds.PatientName = "ANONYMOUS^ANONYMOUS"
    # a retained private block to confirm it survives re-identification
    block = ds.private_block(0x0009, "DICOM_PLATFORM", create=True)
    block.add_new(0x01, "LO", "alias-xyz")

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def _read(b: bytes):
    return pydicom.dcmread(io.BytesIO(b))


def test_reinjects_phi_tags():
    out = reidentify_dicom(_make_deid_dicom(), {"PatientName": "Doe^Jane", "PatientID": "MRN-12345"})
    ds = _read(out)
    assert str(ds.PatientName) == "Doe^Jane"
    assert ds.PatientID == "MRN-12345"


def test_preserves_private_block():
    out = reidentify_dicom(_make_deid_dicom(), {"PatientName": "Doe^Jane"})
    ds = _read(out)
    block = ds.private_block(0x0009, "DICOM_PLATFORM")
    assert block[0x01].value == "alias-xyz"


def test_none_value_skipped():
    out = reidentify_dicom(_make_deid_dicom(), {"PatientName": "Doe^Jane", "PatientID": None})
    ds = _read(out)
    assert "PatientID" not in ds


def test_unknown_keyword_skipped_gracefully():
    # Should not raise on an unknown DICOM keyword
    out = reidentify_dicom(_make_deid_dicom(), {"NotARealDicomKeyword": "x", "PatientName": "Doe^Jane"})
    ds = _read(out)
    assert str(ds.PatientName) == "Doe^Jane"
