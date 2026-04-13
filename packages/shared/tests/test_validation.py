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
