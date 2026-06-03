"""Tests for packages/shared/shared/validation.py — PS3.15 3-tier PHI checker.

Uses synthetic pydicom Datasets rather than real DICOM files so there are no
binary fixture dependencies.
"""

import io
import sys
import os

# Ensure the shared package root is on sys.path (same pattern as other tests)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pydicom
import pytest
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from shared.validation import AssessmentResult, assess_phi_tags


# ── DICOM builder helper ──────────────────────────────────────────────────────


def _make_dicom_bytes(
    patient_name: str | None = None,
    patient_id: str | None = None,
    patient_birth_date: str | None = None,
    institution_name: str | None = None,
    include_private_tag: bool = False,
) -> bytes:
    """Build minimal DICOM Part 10 bytes with the requested PHI tags only."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)

    # Mandatory structural tags
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()

    if patient_name is not None:
        ds.PatientName = patient_name
    if patient_id is not None:
        ds.PatientID = patient_id
    if patient_birth_date is not None:
        ds.PatientBirthDate = patient_birth_date
    if institution_name is not None:
        ds.InstitutionName = institution_name

    if include_private_tag:
        ds.add_new([0x0009, 0x0011], "LO", "SomePrivateValue")

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


# ── strict=True tests ─────────────────────────────────────────────────────────


def test_strict_tag_absent_not_in_violations():
    """strict=True: tag absent → not in violations."""
    dcm = _make_dicom_bytes()  # no PHI tags set
    result = assess_phi_tags(dcm, strict=True)
    assert "PatientName" not in result.violations


def test_strict_tag_present_in_violations():
    """strict=True: PatientName present with 'JOHN DOE' → in violations."""
    dcm = _make_dicom_bytes(patient_name="JOHN DOE")
    result = assess_phi_tags(dcm, strict=True)
    assert "PatientName" in result.violations


def test_strict_empty_value_still_violation():
    """strict=True: even an empty PatientName is a violation (tag is present)."""
    dcm = _make_dicom_bytes(patient_name="")
    result = assess_phi_tags(dcm, strict=True)
    assert "PatientName" in result.violations


# ── strict=False (3-tier) tests ───────────────────────────────────────────────


def test_non_strict_tag_absent_clean():
    """strict=False: tag absent → empty violations and warnings."""
    dcm = _make_dicom_bytes()
    result = assess_phi_tags(dcm, strict=False)
    assert result.violations == []
    assert result.warnings == []


def test_non_strict_patient_name_empty_is_warning():
    """strict=False: PatientName='' → in warnings, not violations."""
    dcm = _make_dicom_bytes(patient_name="")
    result = assess_phi_tags(dcm, strict=False)
    assert "PatientName" in result.warnings
    assert "PatientName" not in result.violations


def test_non_strict_patient_name_all_carets_is_warning():
    """strict=False: PatientName='^^^^^' → in warnings, not violations."""
    dcm = _make_dicom_bytes(patient_name="^^^^^")
    result = assess_phi_tags(dcm, strict=False)
    assert "PatientName" in result.warnings
    assert "PatientName" not in result.violations


def test_non_strict_patient_name_real_value_is_violation():
    """strict=False: PatientName='JOHN DOE' → in violations."""
    dcm = _make_dicom_bytes(patient_name="JOHN DOE")
    result = assess_phi_tags(dcm, strict=False)
    assert "PatientName" in result.violations
    assert "PatientName" not in result.warnings


def test_non_strict_birth_date_zeroed_is_warning():
    """strict=False: PatientBirthDate='00000000' → in warnings."""
    dcm = _make_dicom_bytes(patient_birth_date="00000000")
    result = assess_phi_tags(dcm, strict=False)
    assert "PatientBirthDate" in result.warnings
    assert "PatientBirthDate" not in result.violations


def test_non_strict_birth_date_real_value_is_violation():
    """strict=False: PatientBirthDate='19820315' → in violations."""
    dcm = _make_dicom_bytes(patient_birth_date="19820315")
    result = assess_phi_tags(dcm, strict=False)
    assert "PatientBirthDate" in result.violations
    assert "PatientBirthDate" not in result.warnings


def test_non_strict_private_tag_in_private_groups():
    """strict=False: private tag present → in private_tag_groups, not violations."""
    dcm = _make_dicom_bytes(include_private_tag=True)
    result = assess_phi_tags(dcm, strict=False)
    assert len(result.private_tag_groups) >= 1
    # Private tag groups should not bleed into PS3.15 violations
    assert result.violations == []


def test_non_strict_completely_clean_file():
    """strict=False: completely clean file → empty violations, warnings, private_tags."""
    dcm = _make_dicom_bytes()
    result = assess_phi_tags(dcm, strict=False)
    assert result.violations == []
    assert result.warnings == []
    assert result.private_tag_groups == []


# ── Dummy value coverage (R2/R3) ─────────────────────────────────────────────
# All values written by _VR_DUMMY_VALUES in anonymise.py must be treated as
# known-dummy (warning, not violation) in non-strict mode.


def test_dummy_da_19000101_is_not_violation():
    """strict=False: PatientBirthDate='19000101' (DA dummy) → warning, not violation."""
    dcm = _make_dicom_bytes(patient_birth_date="19000101")
    result = assess_phi_tags(dcm, strict=False)
    assert "PatientBirthDate" in result.warnings
    assert "PatientBirthDate" not in result.violations


def test_dummy_pn_anonymous_anonymous_is_not_violation():
    """strict=False: PatientName='ANONYMOUS^ANONYMOUS' → warning, not violation."""
    dcm = _make_dicom_bytes(patient_name="ANONYMOUS^ANONYMOUS")
    result = assess_phi_tags(dcm, strict=False)
    assert "PatientName" in result.warnings
    assert "PatientName" not in result.violations


def test_is_dummy_value_19000101():
    """_is_dummy_value('19000101') → True (DA dummy written by anon engine)."""
    from shared.validation import _is_dummy_value
    assert _is_dummy_value("19000101") is True


def test_is_dummy_value_anonymous_anonymous():
    """_is_dummy_value('ANONYMOUS^ANONYMOUS') → True."""
    from shared.validation import _is_dummy_value
    assert _is_dummy_value("ANONYMOUS^ANONYMOUS") is True


def test_is_dummy_value_dt_datetime():
    """_is_dummy_value('19000101000000.000000') → True (DT dummy)."""
    from shared.validation import _is_dummy_value
    assert _is_dummy_value("19000101000000.000000") is True


def test_is_dummy_value_tm_six_decimals():
    """_is_dummy_value('000000.000000') → True (TM dummy, 6-decimal variant)."""
    from shared.validation import _is_dummy_value
    assert _is_dummy_value("000000.000000") is True


def test_is_dummy_value_as_age():
    """_is_dummy_value('000Y') → True (AS age dummy, case-insensitive)."""
    from shared.validation import _is_dummy_value
    assert _is_dummy_value("000Y") is True


def test_is_dummy_value_anon_sh():
    """_is_dummy_value('ANON') → True (SH short-string dummy)."""
    from shared.validation import _is_dummy_value
    assert _is_dummy_value("ANON") is True


def test_is_dummy_value_real_date_is_not_dummy():
    """_is_dummy_value('20230115') → False (real date must not be confused)."""
    from shared.validation import _is_dummy_value
    assert _is_dummy_value("20230115") is False


def test_is_dummy_value_real_name_is_not_dummy():
    """_is_dummy_value('John^Smith') → False (real PN must not be confused)."""
    from shared.validation import _is_dummy_value
    assert _is_dummy_value("John^Smith") is False


def test_is_dummy_value_empty_string():
    """_is_dummy_value('') → True (empty value is always dummy)."""
    from shared.validation import _is_dummy_value
    assert _is_dummy_value("") is True


def test_correctly_anonymised_file_zero_violations():
    """A correctly anonymised file (DA+PN dummies) → zero violations in non-strict."""
    import io
    import pydicom
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    file_meta = FileMetaDataset()
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.PatientBirthDate = "19000101"
    ds.PatientName = "ANONYMOUS^ANONYMOUS"

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    result = assess_phi_tags(buf.getvalue(), strict=False)
    assert result.violations == [], f"Expected no violations, got {result.violations}"


# ── Sequence walking (R1) ─────────────────────────────────────────────────────
# PHI tags nested inside DICOM sequences must be detected by assess_phi_tags().


def _make_dicom_with_sequence_phi(
    child_patient_name: str = "PHI^INSIDE^SEQ",
    child_patient_name_dummy: bool = False,
) -> bytes:
    """Build a DICOM file with a PatientName tag nested inside ReferencedStudySequence.

    Uses add_new() with the tag number to ensure the element is properly serialised
    as a DICOM DataElement (not just a Python attribute).
    ReferencedStudySequence (0008,1110) is a well-known SQ tag in pydicom's dict.
    """
    import io
    from pydicom.dataset import FileDataset, FileMetaDataset, Dataset
    from pydicom.dataelem import DataElement
    from pydicom.sequence import Sequence
    from pydicom.tag import Tag
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    file_meta = FileMetaDataset()
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()

    # Build a sequence item with a nested PatientName
    item = Dataset()
    item.PatientName = "ANONYMOUS^ANONYMOUS" if child_patient_name_dummy else child_patient_name

    # ReferencedStudySequence (0008,1110) — known SQ tag in pydicom dictionary.
    # Must use add_new() with tag number to get a proper DataElement in the file;
    # attribute-name assignment of unrecognised keywords is silently dropped on save.
    ref_study_tag = Tag(0x0008, 0x1110)
    ds.add_new(ref_study_tag, 'SQ', Sequence([item]))

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def test_sequence_phi_detected_referenced_study():
    """PHI inside ReferencedStudySequence → violation in strict mode."""
    dcm = _make_dicom_with_sequence_phi()
    result = assess_phi_tags(dcm, strict=True)
    assert "PatientName" in result.violations, (
        "PatientName inside ReferencedStudySequence should be a violation"
    )


def test_sequence_phi_detected_non_strict():
    """PHI inside ReferencedStudySequence → violation in non-strict mode."""
    dcm = _make_dicom_with_sequence_phi()
    result = assess_phi_tags(dcm, strict=False)
    assert "PatientName" in result.violations


def test_sequence_dummy_value_is_warning_not_violation():
    """Dummy PatientName inside sequence → warning, not violation (non-strict)."""
    dcm = _make_dicom_with_sequence_phi(child_patient_name_dummy=True)
    result = assess_phi_tags(dcm, strict=False)
    assert "PatientName" in result.warnings
    assert "PatientName" not in result.violations


def test_top_level_phi_still_detected_after_walk():
    """Regression: top-level PatientName is still detected after walk change."""
    dcm = _make_dicom_bytes(patient_name="TOP^LEVEL^PHI")
    result = assess_phi_tags(dcm, strict=True)
    assert "PatientName" in result.violations


def test_empty_sequence_no_crash():
    """Empty sequence (zero items) → no violation, no crash."""
    import io
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.dataelem import DataElement
    from pydicom.sequence import Sequence
    from pydicom.tag import Tag
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    file_meta = FileMetaDataset()
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.add_new(Tag(0x0008, 0x1110), 'SQ', Sequence([]))  # ReferencedStudySequence — empty

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    result = assess_phi_tags(buf.getvalue(), strict=False)
    assert result.violations == []


def test_same_phi_tag_top_and_nested_counted_once():
    """PatientName at top level AND inside sequence → counted once, not twice."""
    import io
    from pydicom.dataset import FileDataset, FileMetaDataset, Dataset
    from pydicom.dataelem import DataElement
    from pydicom.sequence import Sequence
    from pydicom.tag import Tag
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    file_meta = FileMetaDataset()
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.PatientName = "TOP^LEVEL"
    item = Dataset()
    item.PatientName = "NESTED^PHI"
    ds.add_new(Tag(0x0008, 0x1110), 'SQ', Sequence([item]))  # ReferencedStudySequence

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    result = assess_phi_tags(buf.getvalue(), strict=True)
    assert result.violations.count("PatientName") == 1, (
        "PatientName should appear exactly once even if present at multiple nesting levels"
    )


# ── AssessmentResult structure ────────────────────────────────────────────────


def test_assessment_result_is_dataclass():
    """AssessmentResult is a plain dataclass with the expected fields."""
    r = AssessmentResult()
    assert r.violations == []
    assert r.warnings == []
    assert r.private_tag_groups == []


def test_violations_and_warnings_are_sorted():
    """Both violations and warnings lists are returned in sorted order."""
    # Add multiple PS3.15 tags so we can verify sort order
    dcm = _make_dicom_bytes(
        patient_name="Smith^John",
        institution_name="General Hospital",
    )
    result_strict = assess_phi_tags(dcm, strict=True)
    assert result_strict.violations == sorted(result_strict.violations)

    dcm2 = _make_dicom_bytes(
        patient_name="^^^^^",
        institution_name="",
    )
    result_non_strict = assess_phi_tags(dcm2, strict=False)
    assert result_non_strict.warnings == sorted(result_non_strict.warnings)
