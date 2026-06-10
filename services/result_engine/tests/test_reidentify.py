"""Tests for result_engine.reidentify — PHI re-injection into AI result DICOM."""

import io

import pydicom
import pytest
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from result_engine.reidentify import reidentify_dicom


def _make_dicom_bytes(
    patient_name: str = "ANON",
    patient_id: str = "ANON_ID",
    sop_uid: str = "1.2.3.4.5",
) -> bytes:
    """Build minimal valid DICOM Part-10 bytes using a FileDataset with preamble."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.PatientName = patient_name
    ds.PatientID = patient_id
    ds.PatientBirthDate = "19800101"
    ds.PatientSex = "M"
    ds.AccessionNumber = "ACC001"
    ds.StudyInstanceUID = "1.2.3"
    ds.is_implicit_VR = False
    ds.is_little_endian = True

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


class TestReidentifyDicom:
    def test_injects_patient_name_and_id(self):
        """PHI tags are written into the DICOM dataset."""
        raw = _make_dicom_bytes(patient_name="ANON", patient_id="ANON_ID")
        phi = {"PatientName": "Smith^John", "PatientID": "MRN-9999"}

        result = reidentify_dicom(raw, phi)

        ds = pydicom.dcmread(io.BytesIO(result))
        assert str(ds.PatientName) == "Smith^John"
        assert ds.PatientID == "MRN-9999"

    def test_injects_all_standard_phi_fields(self):
        """All expected PHI fields are re-injected correctly."""
        raw = _make_dicom_bytes()
        phi = {
            "PatientName": "Doe^Jane",
            "PatientID": "P-12345",
            "PatientBirthDate": "19750315",
            "PatientSex": "F",
            "AccessionNumber": "ACC-999",
            "StudyInstanceUID": "1.2.840.99999.1.2.3",
        }

        result = reidentify_dicom(raw, phi)
        ds = pydicom.dcmread(io.BytesIO(result))

        assert str(ds.PatientName) == "Doe^Jane"
        assert ds.PatientID == "P-12345"
        assert ds.PatientBirthDate == "19750315"
        assert ds.PatientSex == "F"
        assert ds.AccessionNumber == "ACC-999"
        assert ds.StudyInstanceUID == "1.2.840.99999.1.2.3"

    def test_unknown_phi_keyword_skipped_gracefully(self):
        """Keywords not valid in DICOM are silently skipped — no exception raised."""
        raw = _make_dicom_bytes()
        phi = {
            "PatientName": "Jones^Bob",
            "NotARealDicomKeyword": "some value",
        }

        result = reidentify_dicom(raw, phi)
        ds = pydicom.dcmread(io.BytesIO(result))
        assert str(ds.PatientName) == "Jones^Bob"

    def test_empty_phi_tags_returns_unchanged_dicom(self):
        """Empty phi_tags dict → output is valid DICOM with original tags."""
        raw = _make_dicom_bytes(patient_name="ORIGINAL")
        result = reidentify_dicom(raw, {})

        ds = pydicom.dcmread(io.BytesIO(result))
        assert str(ds.PatientName) == "ORIGINAL"

    def test_result_is_valid_dicom(self):
        """Output bytes are readable as a valid DICOM Part-10 file."""
        raw = _make_dicom_bytes()
        phi = {"PatientName": "Test^Name"}

        result = reidentify_dicom(raw, phi)
        # Must not raise
        ds = pydicom.dcmread(io.BytesIO(result))
        assert ds.SOPInstanceUID == "1.2.3.4.5"

    def test_invalid_dicom_bytes_raises(self):
        """Non-DICOM input raises pydicom.errors.InvalidDicomError."""
        with pytest.raises(Exception):
            reidentify_dicom(b"NOT DICOM BYTES", {"PatientName": "X"})

    def test_preserves_non_phi_tags(self):
        """Tags not in phi_tags remain unchanged in the output."""
        raw = _make_dicom_bytes(sop_uid="9.8.7.6.5")
        phi = {"PatientName": "New^Name"}

        result = reidentify_dicom(raw, phi)
        ds = pydicom.dcmread(io.BytesIO(result))
        # SOPInstanceUID was not in phi_tags — must be preserved
        assert ds.SOPInstanceUID == "9.8.7.6.5"


def test_reidentify_reexported_from_shared():
    """result_engine.reidentify re-exports the shared implementation (same object)."""
    import result_engine.reidentify as shim
    import shared.reidentify as canonical

    assert shim.reidentify_dicom is canonical.reidentify_dicom
