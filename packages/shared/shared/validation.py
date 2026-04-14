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
from typing import Any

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

# ── VR-appropriate dummy replacement values (single source of truth) ─────────
# Mirrors _VR_DUMMY_VALUES in services/anon_engine/anon_engine/anonymise.py.
# anonymise.py imports this dict instead of defining its own copy so the two
# can never drift apart.  PS3.15 E.3 Attribute Actions.

_VR_DUMMY_VALUES: dict[str, Any] = {
    "DA": "19000101",
    "DT": "19000101000000.000000",
    "TM": "000000.000000",
    "PN": "ANONYMOUS^ANONYMOUS",
    "LO": "ANONYMOUS",
    "CS": "ANONYMOUS",
    "SH": "ANON",
    "ST": "ANONYMOUS",
    "LT": "ANONYMOUS",
    "UT": "ANONYMOUS",
    "IS": "0",
    "DS": "0",
    "AS": "000Y",
    "SL": 0,
    "SS": 0,
    "UL": 0,
    "US": 0,
    "FL": 0.0,
    "FD": 0.0,
}

# ── Known dummy / PS3.15 Z-action compliant values ────────────────────────────
# Derived programmatically from _VR_DUMMY_VALUES so the two never drift.
# Additional entries cover common third-party anonymisers and edge cases.

_KNOWN_DUMMY_STRINGS: frozenset[str] = frozenset(
    {str(v).lower() for v in _VR_DUMMY_VALUES.values() if isinstance(v, str)}
    | {
        "",
        "^",
        "^^^^^",
        "00000000",   # DA — zeroed date (alternate zero form)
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

    violations_set: set[str] = set()
    warnings_set: set[str] = set()
    private_groups: set[str] = set()

    # ── PS3.15 tag assessment — recurse into sequences via ds.walk() ──────────
    # walk() visits every element at every nesting depth.  Using sets avoids
    # double-counting the same keyword when the same PS3.15 tag appears at both
    # top level and inside a sequence item.
    def _check_elem(ds_inner: object, element: object) -> None:  # noqa: ARG001
        tag = element.tag  # type: ignore[attr-defined]
        keyword = _PS315_REMOVE_TAGS.get(tag)
        if keyword is None:
            return
        value = element.value  # type: ignore[attr-defined]
        if strict:
            violations_set.add(keyword)
        else:
            if value is None or (isinstance(value, (str, bytes)) and len(value) == 0):
                warnings_set.add(keyword)
            elif _is_dummy_value(value):
                warnings_set.add(keyword)
            else:
                violations_set.add(keyword)

    ds.walk(_check_elem)

    # ── Private tag collection (top-level only per scope boundary) ────────────
    for elem in ds:
        if elem.tag.is_private:
            private_groups.add(hex(elem.tag.group))

    return AssessmentResult(
        violations=sorted(violations_set),
        warnings=sorted(warnings_set),
        private_tag_groups=sorted(private_groups),
    )
