"""Tests for the DICOM anonymisation function.

Written test-first (Execution note from plan). Uses synthetic pydicom Datasets
rather than real DICOM files — no binary fixture dependencies.

Tests verify:
  - All 36 PS3.15 E.1 Safe Harbor PHI tags are absent after anonymise()
  - Private tags are removed (remove_private_tags())
  - StudyInstanceUID is replaced with the alias value
  - PHI dict is extracted before stripping
  - Missing PHI tags do not cause errors
  - Tags inside sequences are removed (ds.walk() recursion)
  - alias_id is stored in a private DICOM_PLATFORM block
"""

import io

import pydicom
import pytest
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.sequence import Sequence
from pydicom.tag import Tag
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from anon_engine.anonymise import _PHI_TAGS, anonymise, extract_phi

# ── Helpers ──────────────────────────────────────────────────────────────────

_STUDY_UID = generate_uid()
_ALIAS_PATIENT_ID = "alias-patient-abc123"
_ALIAS_STUDY_UID = generate_uid()


def _make_dicom_bytes(
    patient_name: str = "Smith^John",
    patient_id: str = "MRN-12345",
    study_uid: str | None = None,
    include_sequence_with_phi: bool = False,
    include_existing_private: bool = False,
) -> bytes:
    """Build minimal DICOM Part 10 bytes with configurable PHI tags."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"  # CT Image Storage
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)

    # Mandatory structural tags
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = study_uid or _STUDY_UID
    ds.SeriesInstanceUID = generate_uid()
    ds.StudyDate = "20240101"
    ds.StudyTime = "120000.000000"

    # PHI tags — the full set covered by anonymise()
    ds.PatientName = patient_name
    ds.PatientID = patient_id
    ds.PatientBirthDate = "19800101"
    ds.PatientSex = "M"
    ds.PatientAge = "044Y"
    ds.PatientWeight = "75.0"
    ds.PatientSize = "1.75"
    ds.ReferringPhysicianName = "Jones^Mary"
    ds.InstitutionName = "General Hospital"
    ds.InstitutionAddress = "123 Main St"
    ds.InstitutionalDepartmentName = "Radiology"
    ds.OperatorsName = "Operator^Name"
    ds.PhysiciansOfRecord = "Physician^Name"
    ds.PerformingPhysicianName = "Performer^Name"
    ds.DerivationDescription = "original"
    ds.AdmittingDiagnosesDescription = "Some diagnosis"
    ds.StudyDescription = "Chest CT"
    ds.SeriesDescription = "Axial"

    if include_sequence_with_phi:
        # RequestAttributesSequence — PHI-bearing tags inside a sequence item
        # ds.walk() must recurse into sequences to strip these.
        seq_item = Dataset()
        seq_item.PatientName = "PHI_Inside_Sequence"
        seq_item.ScheduledPerformingPhysicianName = "SchedPhysician^Name"
        ds.RequestAttributesSequence = Sequence([seq_item])

    if include_existing_private:
        # Private tag that remove_private_tags() should eliminate
        ds.add_new([0x0009, 0x0011], "LO", "ExistingPrivateValue")

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


# ── Core PHI removal ──────────────────────────────────────────────────────────


def test_patient_name_absent_after_anonymise():
    """PatientName tag (0010,0010) is removed by anonymise()."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert Tag(0x0010, 0x0010) not in ds, "PatientName tag still present after anonymise()"


def test_patient_id_absent_after_anonymise():
    """PatientID tag (0010,0020) is removed by anonymise()."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert Tag(0x0010, 0x0020) not in ds, "PatientID tag still present after anonymise()"


def test_patient_birth_date_absent_after_anonymise():
    """PatientBirthDate tag (0010,0030) is removed by anonymise()."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert Tag(0x0010, 0x0030) not in ds, "PatientBirthDate tag still present after anonymise()"


def test_all_phi_tags_absent_after_anonymise():
    """Every tag in _PHI_TAGS is absent from the anonymised output."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    for tag in _PHI_TAGS:
        assert tag not in ds, f"PHI tag {tag} still present after anonymise()"


def test_private_tags_removed_after_anonymise():
    """All odd-group (private) tags from the original file are removed."""
    raw = _make_dicom_bytes(include_existing_private=True)
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    # All private groups are odd-numbered (0009, 000B, ..., FFFD)
    non_platform_private = [
        elem for elem in ds
        if elem.tag.group % 2 == 1 and elem.tag.group != 0x0009
    ]
    assert len(non_platform_private) == 0, (
        f"Original private tags not removed: {non_platform_private}"
    )
    # Also verify original private data (0009,0011) is gone
    assert pydicom.tag.Tag(0x0009, 0x0011) not in ds


# ── UID replacement ───────────────────────────────────────────────────────────


def test_study_instance_uid_replaced_with_alias():
    """StudyInstanceUID in the anonymised file equals alias_study_uid."""
    original_uid = generate_uid()
    raw = _make_dicom_bytes(study_uid=original_uid)

    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert str(ds.StudyInstanceUID) == _ALIAS_STUDY_UID
    assert str(ds.StudyInstanceUID) != original_uid


# ── PHI extraction ────────────────────────────────────────────────────────────


def test_phi_dict_returned_by_anonymise():
    """anonymise() returns (bytes, phi_dict) where phi_dict contains extracted PHI."""
    raw = _make_dicom_bytes(patient_name="Doe^Jane", patient_id="MRN-99999")

    _, phi_dict = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    assert isinstance(phi_dict, dict)
    assert phi_dict.get("PatientName") == "Doe^Jane"
    assert phi_dict.get("PatientID") == "MRN-99999"
    assert phi_dict.get("PatientBirthDate") == "19800101"


def test_extract_phi_returns_present_tags():
    """extract_phi() returns a dict of present PHI tag values."""
    raw = _make_dicom_bytes(patient_name="Test^Patient", patient_id="MRN-001")
    ds = pydicom.dcmread(io.BytesIO(raw))

    phi = extract_phi(ds)

    assert phi["PatientName"] == "Test^Patient"
    assert phi["PatientID"] == "MRN-001"
    assert phi["PatientBirthDate"] == "19800101"


# ── Edge cases ────────────────────────────────────────────────────────────────


def test_missing_phi_tag_no_error():
    """anonymise() handles DICOM files missing optional PHI tags without KeyError."""
    # Build a DICOM with only mandatory structural tags — no optional PHI tags set
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    # PatientName, PatientBirthDate, etc. intentionally absent

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    raw = buf.getvalue()

    # Must not raise
    result_bytes, phi_dict = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    assert result_bytes is not None
    assert isinstance(phi_dict, dict)


def test_phi_tags_in_sequences_removed():
    """ds.walk() recursion strips PHI tags nested inside sequence items.

    The sequence itself (RequestAttributesSequence) must survive — walk()
    removes PHI *elements* within items, not the sequence container.
    """
    raw = _make_dicom_bytes(include_sequence_with_phi=True)

    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    # The sequence container must survive — only PHI elements inside are stripped
    assert hasattr(ds, "RequestAttributesSequence"), (
        "RequestAttributesSequence was removed entirely; "
        "walk() should strip PHI elements within items, not the sequence itself"
    )
    for seq_item in ds.RequestAttributesSequence:
        assert Tag(0x0010, 0x0010) not in seq_item, (
            "PatientName (0010,0010) still present inside sequence item"
        )


# ── Private alias block ───────────────────────────────────────────────────────


def test_alias_patient_id_stored_in_private_block():
    """alias_patient_id is stored in a DICOM_PLATFORM private block after anonymise()."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    # Verify the DICOM_PLATFORM private block exists and holds alias_patient_id
    block = ds.private_block(0x0009, "DICOM_PLATFORM")
    assert block is not None
    elem = block[0x01]
    assert elem.value == _ALIAS_PATIENT_ID


def test_alias_added_after_remove_private_tags():
    """The alias private block survives even when existing private tags are stripped."""
    # File has existing private data that remove_private_tags() should erase
    raw = _make_dicom_bytes(include_existing_private=True)
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    # Original private tag gone
    assert pydicom.tag.Tag(0x0009, 0x0011) not in ds
    # DICOM_PLATFORM alias block present
    block = ds.private_block(0x0009, "DICOM_PLATFORM")
    assert block[0x01].value == _ALIAS_PATIENT_ID


# ── Error handling ────────────────────────────────────────────────────────────


def test_anonymise_raises_on_invalid_dicom():
    """anonymise() raises InvalidDicomError when passed non-DICOM bytes."""
    garbage = b"this is not a dicom file at all"

    with pytest.raises(pydicom.errors.InvalidDicomError):
        anonymise(garbage, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)


# ── SHA-256 checksums ─────────────────────────────────────────────────────────


def test_anonymised_bytes_differ_from_original():
    """The anonymised DICOM bytes differ from the original (PHI was actually stripped)."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    assert result_bytes != raw
