"""PS3.15 post-anonymisation PHI presence checker.

validate_phi_removed(anonymised_bytes) reads the DICOM dataset and returns a list
of DICOM keyword names for any PS3.15 Basic Confidentiality Profile "remove" tags
that are still present. An empty list means the file passes PS3.15 validation.

This check runs after anonymisation regardless of the anonymisation profile used.
If a custom profile chose "keep" for a tag that is on the PS3.15 remove list, the
validation will flag it — because the file should not be forwarded externally.

Note: Only top-level tags are checked (not nested inside sequences). Sequence
items may also contain PHI but are governed by the anonymise() walk, not this
post-hoc check.
"""

import io
import logging

import pydicom
from pydicom.tag import Tag

logger = logging.getLogger(__name__)

# ── PS3.15 E.1 Basic Confidentiality Profile — tags that MUST be absent ──────
#
# Source of truth is now packages/shared/shared/validation.py — kept here for
# backward compatibility.  Any changes to this tag list must be mirrored in the
# shared package.
#
# Mirrors the _PHI_TAGS set in anonymise.py (source of truth for anonymisation)
# but stored as a keyword-name mapping so violation reports are human-readable.
# Any tag present in this dict that is still in the dataset after anonymisation
# is a PS3.15 compliance violation.

_PS315_REMOVE_TAGS: dict[Tag, str] = {
    # Patient identification
    Tag(0x0010, 0x0010): "PatientName",
    Tag(0x0010, 0x0020): "PatientID",
    Tag(0x0010, 0x0021): "IssuerOfPatientID",
    Tag(0x0010, 0x0030): "PatientBirthDate",
    Tag(0x0010, 0x0040): "PatientSex",
    Tag(0x0010, 0x1000): "OtherPatientIDs",
    Tag(0x0010, 0x1001): "OtherPatientNames",
    Tag(0x0010, 0x1090): "MedicalRecordLocator",
    # Patient demographics
    Tag(0x0010, 0x1010): "PatientAge",
    Tag(0x0010, 0x1020): "PatientSize",
    Tag(0x0010, 0x1030): "PatientWeight",
    Tag(0x0010, 0x1040): "PatientAddress",
    Tag(0x0010, 0x2000): "MedicalAlerts",
    Tag(0x0010, 0x2110): "Allergies",
    Tag(0x0010, 0x2150): "CountryOfResidence",
    Tag(0x0010, 0x2152): "RegionOfResidence",
    Tag(0x0010, 0x2154): "PatientTelephoneNumbers",
    Tag(0x0010, 0x2160): "EthnicGroup",
    Tag(0x0010, 0x21C0): "PregnancyStatus",
    Tag(0x0010, 0x21D0): "LastMenstrualDate",
    Tag(0x0010, 0x2297): "ResponsiblePerson",
    Tag(0x0010, 0x2299): "ResponsibleOrganization",
    Tag(0x0010, 0x4000): "PatientComments",
    # Study / accession identifiers
    Tag(0x0008, 0x0050): "AccessionNumber",
    # Institution / facility
    Tag(0x0008, 0x0080): "InstitutionName",
    Tag(0x0008, 0x0081): "InstitutionAddress",
    Tag(0x0008, 0x0082): "InstitutionCodeSequence",
    Tag(0x0008, 0x1040): "InstitutionalDepartmentName",
    # Referring and performing physicians
    Tag(0x0008, 0x0090): "ReferringPhysicianName",
    Tag(0x0008, 0x0092): "ReferringPhysicianAddress",
    Tag(0x0008, 0x0094): "ReferringPhysicianTelephoneNumbers",
    Tag(0x0008, 0x1048): "PhysiciansOfRecord",
    Tag(0x0008, 0x1050): "PerformingPhysicianName",
    Tag(0x0008, 0x1060): "NameOfPhysiciansReadingStudy",
    Tag(0x0008, 0x1070): "OperatorsName",
    Tag(0x0008, 0x1080): "AdmittingDiagnosesDescription",
    # Study and series descriptions (may contain PHI in free text)
    Tag(0x0008, 0x1030): "StudyDescription",
    Tag(0x0008, 0x103E): "SeriesDescription",
    Tag(0x0008, 0x2111): "DerivationDescription",
}


_DEMO_TAGS: frozenset[Tag] = frozenset(
    Tag(int(h[:4], 16), int(h[4:], 16)) for h in {"00101010", "00101020", "00101030", "00100040"}
)

_CODE_113108 = "113108"  # DICOM Retain Patient Characteristics option


def _has_retain_characteristics(ds) -> bool:
    """Return True if the dataset asserts the 113108 Retain Patient Characteristics option."""
    seq = getattr(ds, "DeidentificationMethodCodeSequence", None)
    if not seq:
        return False
    return any(
        getattr(item, "CodeValue", None) == _CODE_113108
        for item in seq
    )


def validate_phi_removed(anonymised_bytes: bytes) -> list[str]:
    """Verify that PS3.15 PHI tags have been removed from anonymised DICOM bytes.

    Reads the dataset (skipping pixel data for speed) and checks each tag in
    the PS3.15 Basic Confidentiality Profile "remove" list. Returns a sorted
    list of keyword names for any that are still present.

    Tags permitted by an asserted DICOM compliance option are excluded:
    - 113108 (Retain Patient Characteristics): PatientAge, PatientSex,
      PatientSize, PatientWeight are legitimately kept.

    An empty return value means the file passes PS3.15 top-level validation.
    A non-empty list means PHI tags remain — the study must NOT be forwarded.

    Args:
        anonymised_bytes: Raw bytes of the anonymised DICOM file.

    Returns:
        Sorted list of DICOM keyword names for tags that remain (violations).
        Empty list on a clean file.

    Raises:
        pydicom.errors.InvalidDicomError: If the bytes are not valid DICOM.
    """
    ds = pydicom.dcmread(io.BytesIO(anonymised_bytes), stop_before_pixels=True)
    retain_chars = _has_retain_characteristics(ds)
    violations = [
        keyword
        for tag, keyword in _PS315_REMOVE_TAGS.items()
        if tag in ds and not (retain_chars and tag in _DEMO_TAGS)
    ]
    violations.sort()
    if violations:
        logger.warning("PS3.15 validation: %d PHI tag(s) remain: %s", len(violations), violations)
    return violations
