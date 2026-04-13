"""PS3.15 3-tier PHI presence checker for DICOM assurance gate.

assess_phi_tags(dcm_bytes, strict=True) → AssessmentResult

strict=True  (default): Any PS3.15 tag present → violation (anon engine behavior)
strict=False: 3-tier check for assurance gate:
  - Tag absent → clean
  - Tag present but empty/zero-length/known-dummy → warning (PS3.15 Z-action compliant)
  - Tag present with non-empty real value → violation
"""

import io
from dataclasses import dataclass, field

import pydicom
from pydicom.tag import Tag

# Allow malformed-length tags to be read as UN rather than raising
pydicom.config.convert_wrong_length_to_UN = True

# ── PS3.15 E.1 Basic Confidentiality Profile — tags that MUST be absent ──────
#
# Mirrors the _PS315_REMOVE_TAGS in services/anon_engine/anon_engine/validation.py
# (source of truth for this mapping — the anon_engine copy is kept for backward
# compatibility only).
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

# ── Known dummy / PS3.15 Z-action compliant values ────────────────────────────
# These are values that anonymisers commonly write when the tag action is Z
# (zero or dummy) rather than X (remove).  Their presence is a warning, not a
# hard violation, in non-strict mode.

_KNOWN_DUMMY_STRINGS: frozenset[str] = frozenset(
    {
        "",
        "^^^^^",
        "^",
        "00000000",       # DA — zeroed date
        "000000.000",     # TM — zeroed time
        "anonymous",
        "unknown",
        "removed",
        "none",
    }
)


def _is_dummy_value(value: object) -> bool:
    """Return True if *value* looks like a PS3.15 Z-action dummy rather than real PHI.

    Handles pydicom PersonName objects, plain strings, and numeric types.
    """
    raw = str(value).strip()
    lower = raw.lower()

    if lower in _KNOWN_DUMMY_STRINGS:
        return True

    # All-caret PN padding (e.g. "^^^^") — no actual name components
    if raw and all(c == "^" for c in raw):
        return True

    # All-zero UID pattern: starts with "0." or consists only of digits and dots
    # with leading zeros suggesting a zeroed-out UID
    if raw and all(c in "0123456789." for c in raw):
        if raw.startswith("0.") or raw == "0":
            return True

    return False


@dataclass
class AssessmentResult:
    """Result of a PS3.15 PHI assessment.

    Attributes:
        violations: PS3.15 tag keywords that contain real PHI content.
        warnings:   PS3.15 tag keywords present but holding empty/dummy values
                    (only populated in non-strict mode).
        private_tag_groups: Hex group IDs (e.g. "0x0009") of any private tag
                            groups found in the dataset.
    """

    violations: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    private_tag_groups: list[str] = field(default_factory=list)


def assess_phi_tags(dcm_bytes: bytes, strict: bool = True) -> AssessmentResult:
    """Assess PS3.15 PHI presence in DICOM bytes.

    Args:
        dcm_bytes: Raw bytes of a DICOM file (Part 10 or raw dataset).
        strict:    When True (default), any PS3.15 tag present is a violation
                   regardless of its value — mirrors the anon engine's
                   ``validate_phi_removed()`` behaviour.
                   When False, applies the 3-tier assurance gate logic:
                   absent → clean, empty/dummy → warning, real value → violation.

    Returns:
        :class:`AssessmentResult` with sorted ``violations``, ``warnings``, and
        ``private_tag_groups`` lists.

    Raises:
        pydicom.errors.InvalidDicomError: If the bytes are not valid DICOM.
    """
    ds = pydicom.dcmread(io.BytesIO(dcm_bytes), stop_before_pixels=True)

    violations: list[str] = []
    warnings: list[str] = []
    private_groups: set[str] = set()

    # ── PS3.15 tag assessment ─────────────────────────────────────────────────
    for tag, keyword in _PS315_REMOVE_TAGS.items():
        if tag not in ds:
            continue

        if strict:
            violations.append(keyword)
        else:
            elem = ds[tag]
            value = elem.value

            # Treat empty / zero-length as dummy
            if value is None or (isinstance(value, (str, bytes)) and len(value) == 0):
                warnings.append(keyword)
            elif _is_dummy_value(value):
                warnings.append(keyword)
            else:
                violations.append(keyword)

    # ── Private tag collection (both modes) ───────────────────────────────────
    for elem in ds:
        if elem.tag.is_private:
            private_groups.add(hex(elem.tag.group))

    violations.sort()
    warnings.sort()

    return AssessmentResult(
        violations=violations,
        warnings=warnings,
        private_tag_groups=sorted(private_groups),
    )
