"""PS3.15 tag sets + VR dummy values — the single source of truth.

Previously these lived in three places that had to be kept in sync by hand
(``anon_engine/anonymise.py`` ``_PHI_TAGS``, ``anon_engine/validation.py`` and
``shared/validation.py`` ``_PS315_REMOVE_TAGS``, plus two copies of
``_VR_DUMMY_VALUES``). They are unified here: ``_PHI_TAGS`` is *derived* from
``_PS315_REMOVE_TAGS`` so the anonymisation set and the validation set can never
drift.
"""

from __future__ import annotations

from typing import Any

import pydicom
from pydicom.tag import Tag

# Treat malformed private tags (odd byte length) as Unknown VR instead of
# raising — some scanner vendors embed non-standard private elements.
pydicom.config.convert_wrong_length_to_UN = True

# ── PS3.15 E.1 Basic Confidentiality Profile — tags that MUST be absent ──────
# Tag → human-readable keyword (for violation reports). AccessionNumber
# (0008,0050) is included — a direct study identifier needed for re-ID that must
# not leak. Tags governed only by the profile (dates/times/order numbers) are
# NOT listed here; they default to 'remove' only when a profile lists them.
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

# Derived — the anonymisation "remove these" set IS the validation set. One source.
_PHI_TAGS: frozenset[Tag] = frozenset(_PS315_REMOVE_TAGS)

# ── VR-appropriate dummy replacement values (PS3.15 E.3 Attribute Actions) ────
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

# ── Known dummy / PS3.15 Z-action compliant values ───────────────────────────
# Derived from _VR_DUMMY_VALUES so the two never drift; plus common third-party
# anonymiser markers.
_KNOWN_DUMMY_STRINGS: frozenset[str] = frozenset(
    {str(v).lower() for v in _VR_DUMMY_VALUES.values()}
    | {
        "",
        "^",
        "^^^^^",
        "00000000",  # DA — zeroed date (alternate zero form)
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

    # All-zero UID pattern: starts with "0." or only digits/dots with leading zeros
    if raw and all(c in "0123456789." for c in raw):
        if raw.startswith("0.") or raw == "0":
            return True

    return False
