"""Tests for anon_engine.validation — PS3.15 post-anonymisation PHI checker."""

import io

import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.tag import Tag
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from anon_engine.validation import validate_phi_removed, _PS315_REMOVE_TAGS


def _make_clean_dicom(extra_tags: dict | None = None) -> bytes:
    """Build a minimal DICOM Part-10 file with no PHI tags.

    extra_tags is a dict of {keyword: value} added after building the clean base.
    """
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    file_meta.MediaStorageSOPInstanceUID = generate_uid()
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = generate_uid()
    ds.StudyInstanceUID = generate_uid()
    ds.Modality = "CT"
    # No PHI tags by default

    if extra_tags:
        for keyword, value in extra_tags.items():
            setattr(ds, keyword, value)

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


class TestValidatePhiRemoved:
    def test_clean_dicom_returns_empty_list(self):
        """Correctly anonymised DICOM with no PHI tags → empty violations list."""
        clean_bytes = _make_clean_dicom()
        violations = validate_phi_removed(clean_bytes)
        assert violations == []

    def test_detects_patient_name_remaining(self):
        """PatientName still present → reported as violation."""
        dirty_bytes = _make_clean_dicom({"PatientName": "Smith^John"})
        violations = validate_phi_removed(dirty_bytes)
        assert "PatientName" in violations

    def test_detects_patient_id_remaining(self):
        """PatientID still present → reported as violation."""
        dirty_bytes = _make_clean_dicom({"PatientID": "MRN-12345"})
        violations = validate_phi_removed(dirty_bytes)
        assert "PatientID" in violations

    def test_detects_accession_number_remaining(self):
        """AccessionNumber still present → reported as violation."""
        dirty_bytes = _make_clean_dicom({"AccessionNumber": "ACC-99"})
        violations = validate_phi_removed(dirty_bytes)
        assert "AccessionNumber" in violations

    def test_detects_institution_name_remaining(self):
        """InstitutionName still present → reported as violation."""
        dirty_bytes = _make_clean_dicom({"InstitutionName": "General Hospital"})
        violations = validate_phi_removed(dirty_bytes)
        assert "InstitutionName" in violations

    def test_detects_multiple_violations(self):
        """Multiple PHI tags remaining → all reported."""
        dirty_bytes = _make_clean_dicom({
            "PatientName": "Doe^Jane",
            "PatientID": "P-001",
            "PatientBirthDate": "19800101",
            "AccessionNumber": "ACC-001",
        })
        violations = validate_phi_removed(dirty_bytes)
        assert "PatientName" in violations
        assert "PatientID" in violations
        assert "PatientBirthDate" in violations
        assert "AccessionNumber" in violations

    def test_result_is_sorted(self):
        """Violations list is sorted alphabetically."""
        dirty_bytes = _make_clean_dicom({
            "PatientName": "X",
            "AccessionNumber": "A",
            "InstitutionName": "H",
        })
        violations = validate_phi_removed(dirty_bytes)
        assert violations == sorted(violations)

    def test_kept_tag_is_flagged(self):
        """A tag set to 'keep' in a custom profile that remains in the DICOM is flagged.

        This is the key safety property: external forwarding must be blocked even if
        a custom profile intentionally kept a PS3.15 'remove' tag.
        """
        # Simulate a custom profile that kept StudyDescription (which contains PHI risk)
        dirty_bytes = _make_clean_dicom({"StudyDescription": "Patient John Smith - CT Chest"})
        violations = validate_phi_removed(dirty_bytes)
        assert "StudyDescription" in violations

    def test_safe_tags_not_reported(self):
        """Tags not in the PS3.15 remove list do not appear in violations."""
        # Modality, SOPClassUID, SOPInstanceUID, StudyInstanceUID — all safe
        clean_bytes = _make_clean_dicom()
        violations = validate_phi_removed(clean_bytes)
        # None of the safe tags should show up
        assert "Modality" not in violations
        assert "SOPClassUID" not in violations
        assert "StudyInstanceUID" not in violations

    def test_invalid_dicom_raises(self):
        """Non-DICOM bytes raise an exception rather than returning empty list."""
        with pytest.raises(Exception):
            validate_phi_removed(b"NOT_DICOM_BYTES")

    def test_ps315_remove_tags_dict_is_non_empty(self):
        """The _PS315_REMOVE_TAGS dict has a reasonable number of entries."""
        # Sanity check — catches accidental empty dict
        assert len(_PS315_REMOVE_TAGS) >= 20

    def test_referring_physician_flagged(self):
        """ReferringPhysicianName remaining → flagged."""
        dirty_bytes = _make_clean_dicom({"ReferringPhysicianName": "Dr. Smith"})
        violations = validate_phi_removed(dirty_bytes)
        assert "ReferringPhysicianName" in violations
