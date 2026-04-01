"""Tests for the DICOM PHI re-injection function.

Uses synthetic pydicom Datasets — no real DICOM files.

Tests verify:
  - PatientName is re-injected after restore_phi()
  - Multiple PHI tags (PatientName, PatientID, PatientBirthDate) are re-injected
  - Restored bytes are valid DICOM (readable by pydicom.dcmread)
  - Unknown DICOM keywords in phi_tags are silently skipped
  - A tag not present in the processed file is added by restore_phi()
  - Garbage bytes raise pydicom.errors.InvalidDicomError
  - Restored bytes differ from input (PHI was actually re-injected)
"""

import io

import pydicom
import pytest
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from restore_engine.restore import restore_phi


# ── Helpers ──────────────────────────────────────────────────────────────────


def _make_anonymised_dicom_bytes() -> bytes:
    """Build minimal anonymised DICOM bytes — structural tags only, no PHI."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"  # CT Image Storage
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)

    # Mandatory structural tags — no PHI
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


# ── Tests ─────────────────────────────────────────────────────────────────────


def test_restore_phi_reinjects_patient_name():
    """restore_phi on an anonymised DICOM with phi_tags containing PatientName
    results in PatientName being set correctly."""
    processed = _make_anonymised_dicom_bytes()
    phi_tags = {"PatientName": "Smith^John"}

    restored = restore_phi(processed, phi_tags)

    ds = pydicom.dcmread(io.BytesIO(restored))
    assert str(ds.PatientName) == "Smith^John"


def test_restore_phi_reinjects_multiple_tags():
    """PatientName, PatientID, and PatientBirthDate are all re-injected."""
    processed = _make_anonymised_dicom_bytes()
    phi_tags = {
        "PatientName": "Doe^Jane",
        "PatientID": "MRN-99999",
        "PatientBirthDate": "19750615",
    }

    restored = restore_phi(processed, phi_tags)

    ds = pydicom.dcmread(io.BytesIO(restored))
    assert str(ds.PatientName) == "Doe^Jane"
    assert ds.PatientID == "MRN-99999"
    assert ds.PatientBirthDate == "19750615"


def test_restored_dicom_is_valid():
    """Result bytes can be read back with pydicom.dcmread without error."""
    processed = _make_anonymised_dicom_bytes()
    phi_tags = {"PatientName": "Test^Patient", "PatientID": "MRN-001"}

    restored = restore_phi(processed, phi_tags)

    # Must not raise
    ds = pydicom.dcmread(io.BytesIO(restored))
    assert ds is not None


def test_restore_phi_unknown_keyword_skipped():
    """phi_tags with an unknown DICOM keyword does not crash restore_phi."""
    processed = _make_anonymised_dicom_bytes()
    phi_tags = {
        "NotADicomKeyword": "some_value",
        "PatientName": "Smith^John",
    }

    # Must not raise
    restored = restore_phi(processed, phi_tags)

    ds = pydicom.dcmread(io.BytesIO(restored))
    assert str(ds.PatientName) == "Smith^John"


def test_restore_phi_tag_not_in_file_is_added():
    """phi_tags includes a tag not present in the processed file; it gets added."""
    processed = _make_anonymised_dicom_bytes()

    # Confirm PatientID is not present in the anonymised file
    ds_before = pydicom.dcmread(io.BytesIO(processed))
    assert not hasattr(ds_before, "PatientID") or ds_before.get("PatientID") is None

    phi_tags = {"PatientID": "MRN-55555"}

    restored = restore_phi(processed, phi_tags)

    ds_after = pydicom.dcmread(io.BytesIO(restored))
    assert ds_after.PatientID == "MRN-55555"


def test_restore_phi_raises_on_invalid_dicom():
    """Passing garbage bytes raises pydicom.errors.InvalidDicomError."""
    garbage = b"this is not a dicom file at all"
    phi_tags = {"PatientName": "Smith^John"}

    with pytest.raises(pydicom.errors.InvalidDicomError):
        restore_phi(garbage, phi_tags)


def test_restored_bytes_differ_from_input():
    """Result bytes differ from input — PHI was actually re-injected."""
    processed = _make_anonymised_dicom_bytes()
    phi_tags = {"PatientName": "Smith^John", "PatientID": "MRN-12345"}

    restored = restore_phi(processed, phi_tags)

    assert restored != processed
