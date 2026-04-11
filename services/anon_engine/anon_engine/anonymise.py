"""DICOM Safe Harbor PHI tag removal and alias injection.

Implements DICOM PS3.15 E.1 Basic Application Level Confidentiality Profile:
  1. Walk all tags (including sequences) and apply profile-driven tag actions.
  2. For non-Research profiles: remove all private (odd-group) tags via
     ds.remove_private_tags().
  3. Replace StudyInstanceUID with an alias so study correlation is preserved.
  4. Regenerate SOPInstanceUID (each anonymised instance must be unique).
  5. Embed alias_patient_id in a DICOM_PLATFORM private block AFTER removing
     private tags — this ensures the alias survives the anonymisation pass.
  6. Set PS3.15 compliance tags (0012,0062) and (0012,0064).

Tag action semantics (from profile_config dict):
  remove:  delete the element entirely (default for unspecified PHI tags)
  keep:    leave the element unchanged
  replace: substitute with a VR-appropriate dummy value
  offset:  shift date/time elements by date_offset_days; non-date falls back to remove

Security note: Tags are deleted, not zeroed. A recipient cannot distinguish
between "never present" and "redacted" — which is correct for Safe Harbor.

Critical ordering:
    ds.walk(action_callback)  →  ds.remove_private_tags()  →  embed alias

If the alias private block were embedded before remove_private_tags(), it would
be erased along with all other private tags.
"""

import io
import logging
from datetime import date, timedelta
from typing import Any, Callable

import pydicom

# Treat malformed private tags (odd byte length) as Unknown VR instead of
# raising BytesLengthException — some scanner vendors embed non-standard
# private elements (e.g. GE tag 0009,109D) that pydicom cannot parse strictly.
pydicom.config.convert_wrong_length_to_UN = True

from pydicom.dataset import Dataset
from pydicom.sequence import Sequence
from pydicom.tag import Tag
from pydicom.uid import generate_uid

logger = logging.getLogger(__name__)

# ── PS3.15 E.1 Safe Harbor deidentification attribute set ────────────────────
# Defined as raw Tag objects so matching is tag-number based, not keyword based.
# This is robust against pydicom version differences in keyword mappings.
#
# AccessionNumber (0008,0050) is explicitly included — it is a direct study
# identifier required for re-identification (R20) and must not leak through.
#
# Tags controlled only by the profile (dates, times, study order numbers, etc.)
# are NOT listed here. They are governed entirely by the profile_config dict,
# which defaults to 'remove' for any tag it explicitly lists.

_PHI_TAGS: frozenset[Tag] = frozenset([
    # Patient identification
    Tag(0x0010, 0x0010),  # PatientName
    Tag(0x0010, 0x0020),  # PatientID
    Tag(0x0010, 0x0021),  # IssuerOfPatientID
    Tag(0x0010, 0x0030),  # PatientBirthDate
    Tag(0x0010, 0x0040),  # PatientSex
    Tag(0x0010, 0x1000),  # OtherPatientIDs
    Tag(0x0010, 0x1001),  # OtherPatientNames
    Tag(0x0010, 0x1090),  # MedicalRecordLocator
    # Patient demographics
    Tag(0x0010, 0x1010),  # PatientAge
    Tag(0x0010, 0x1020),  # PatientSize
    Tag(0x0010, 0x1030),  # PatientWeight
    Tag(0x0010, 0x1040),  # PatientAddress
    Tag(0x0010, 0x2000),  # MedicalAlerts
    Tag(0x0010, 0x2110),  # Allergies
    Tag(0x0010, 0x2150),  # CountryOfResidence
    Tag(0x0010, 0x2152),  # RegionOfResidence
    Tag(0x0010, 0x2154),  # PatientTelephoneNumbers
    Tag(0x0010, 0x2160),  # EthnicGroup
    Tag(0x0010, 0x21C0),  # PregnancyStatus
    Tag(0x0010, 0x21D0),  # LastMenstrualDate
    Tag(0x0010, 0x2297),  # ResponsiblePerson
    Tag(0x0010, 0x2299),  # ResponsibleOrganization
    Tag(0x0010, 0x4000),  # PatientComments
    # Study / accession identifiers
    Tag(0x0008, 0x0050),  # AccessionNumber — needed for re-ID (R20)
    # Institution / facility
    Tag(0x0008, 0x0080),  # InstitutionName
    Tag(0x0008, 0x0081),  # InstitutionAddress
    Tag(0x0008, 0x0082),  # InstitutionCodeSequence
    Tag(0x0008, 0x1040),  # InstitutionalDepartmentName
    # Referring and performing physicians
    Tag(0x0008, 0x0090),  # ReferringPhysicianName
    Tag(0x0008, 0x0092),  # ReferringPhysicianAddress
    Tag(0x0008, 0x0094),  # ReferringPhysicianTelephoneNumbers
    Tag(0x0008, 0x1048),  # PhysiciansOfRecord
    Tag(0x0008, 0x1050),  # PerformingPhysicianName
    Tag(0x0008, 0x1060),  # NameOfPhysiciansReadingStudy
    Tag(0x0008, 0x1070),  # OperatorsName
    Tag(0x0008, 0x1080),  # AdmittingDiagnosesDescription
    # Study and series descriptions (may contain PHI in free text)
    Tag(0x0008, 0x1030),  # StudyDescription
    Tag(0x0008, 0x103E),  # SeriesDescription
    Tag(0x0008, 0x2111),  # DerivationDescription
])

# Private block creator name — stored in the DICOM file alongside alias elements
_PRIVATE_BLOCK_CREATOR = "DICOM_PLATFORM"

# ── Tag action helpers ────────────────────────────────────────────────────────

# VR-appropriate dummy replacement values (PS3.15 E.3 Attribute Actions)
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


def _offset_da(da_str: str, days: int) -> str:
    """Shift a DICOM DA value (YYYYMMDD) by the given number of days."""
    try:
        original = date(int(da_str[:4]), int(da_str[4:6]), int(da_str[6:8]))
        shifted = original + timedelta(days=days)
        return shifted.strftime("%Y%m%d")
    except (ValueError, IndexError):
        return da_str  # unparseable — leave as-is


def _offset_dt(dt_str: str, days: int) -> str:
    """Shift the date portion of a DICOM DT string by the given number of days."""
    if len(dt_str) < 8:
        return dt_str
    date_part = _offset_da(dt_str[:8], days)
    return date_part + dt_str[8:]


def _apply_date_offset(ds: Dataset, element: Any, days: int) -> None:
    """Apply date offset in place for DA/DT; fall back to remove for other VRs."""
    vr = element.VR
    try:
        if vr == "DA":
            element.value = _offset_da(str(element.value), days)
        elif vr == "DT":
            element.value = _offset_dt(str(element.value), days)
        else:
            # 'offset' applied to a non-date tag: default to remove
            del ds[element.tag]
    except Exception:
        # Corrupt value — remove rather than leave as-is
        del ds[element.tag]


def _apply_replace(ds: Dataset, element: Any) -> None:
    """Replace element value with a VR-appropriate dummy; remove if VR unknown."""
    vr = element.VR
    if vr == "UI":
        element.value = generate_uid()
    elif vr == "SQ":
        element.value = []
    elif vr in _VR_DUMMY_VALUES:
        element.value = _VR_DUMMY_VALUES[vr]
    else:
        del ds[element.tag]


# ── Compliance tags (PS3.15) ──────────────────────────────────────────────────

_CODE_MEANINGS: dict[str, str] = {
    "113100": "Basic Application Level Confidentiality Profile",
    "113106": "Retain Longitudinal Temporal Information Modified Dates Option",
    "113108": "Retain Patient Characteristics Option",
    "113111": "Retain Safe Private Option",
}

# Date/time tags used to detect whether 113106 should be asserted
_DATE_TAGS_HEX: frozenset[str] = frozenset({
    "00080020", "00080021", "00080022", "00080023", "00080025",
    "00080030", "00080031", "00080032", "00080033", "00080035",
    "00100030",  # PatientBirthDate
})

# Patient characteristics tags used to detect whether 113108 should be asserted
_DEMO_TAGS_HEX: frozenset[str] = frozenset({
    "00101010",  # PatientAge
    "00101020",  # PatientSize
    "00101030",  # PatientWeight
    "00100040",  # PatientSex
})


def _determine_compliance_codes(
    profile_config: dict[str, str],
    base_profile: str | None,
) -> list[str]:
    """Derive applicable PS3.15 compliance codes from the active profile.

    113100 (Basic Profile) is always included.
    113106 (Retain Longitudinal Temporal Info — Modified Dates) is asserted when
    any date/time tag is configured with 'offset' action.
    113108 (Retain Patient Characteristics) is asserted when all four demographic
    tags (age, size, weight, sex) are configured with 'keep' action.
    113111 (Retain Safe Private) is asserted only for 'research' base_profile.
    """
    codes = ["113100"]

    if any(profile_config.get(t) == "offset" for t in _DATE_TAGS_HEX):
        codes.append("113106")

    if all(profile_config.get(t) == "keep" for t in _DEMO_TAGS_HEX):
        codes.append("113108")

    if base_profile == "research":
        codes.append("113111")

    return codes


def _set_compliance_tags(ds: Dataset, codes: list[str]) -> None:
    """Set (0012,0062) PatientIdentityRemoved and (0012,0064) deidentification codes."""
    ds.PatientIdentityRemoved = "YES"  # (0012,0062) CS

    seq_items = []
    for code in codes:
        item = Dataset()
        item.CodeValue = code                              # (0008,0100) SH
        item.CodingSchemeDesignator = "DCM"               # (0008,0102) SH
        item.CodeMeaning = _CODE_MEANINGS.get(code, code) # (0008,0104) LO
        seq_items.append(item)

    ds.DeidentificationMethodCodeSequence = Sequence(seq_items)  # (0012,0064) SQ


# ── Walk callback factory ─────────────────────────────────────────────────────


def _make_action_callback(
    profile_config: dict[str, str],
    date_offset_days: int,
) -> Callable[[Dataset, Any], None]:
    """Return a ds.walk() callback that applies profile_config tag actions.

    Decision logic per element:
      1. If the tag is in _PHI_TAGS OR in profile_config: proceed.
         Otherwise: leave it untouched (it is a non-PHI technical tag).
      2. Look up action in profile_config. Default for tags in _PHI_TAGS is
         'remove'; default for profile_config-only tags is the configured action.
      3. Apply action: remove / keep / replace / offset.

    Args:
        profile_config: Mapping of lowercase hex tag address → action string.
        date_offset_days: Days to shift date tags when action is 'offset'.
    """
    def callback(ds: Dataset, element: Any) -> None:
        tag = element.tag
        tag_hex = f"{tag.group:04x}{tag.element:04x}"

        in_phi = tag in _PHI_TAGS
        in_profile = tag_hex in profile_config

        if not in_phi and not in_profile:
            return

        # Tags in _PHI_TAGS not in profile_config default to 'remove'.
        # Tags only in profile_config use their configured action.
        action = profile_config.get(tag_hex, "remove" if in_phi else "keep")

        if action == "keep":
            return
        elif action == "replace":
            _apply_replace(ds, element)
        elif action == "offset":
            _apply_date_offset(ds, element, date_offset_days)
        else:
            # 'remove' or any unrecognised action → delete
            del ds[element.tag]

    return callback


# ── PHI extraction ────────────────────────────────────────────────────────────


def extract_phi(ds: Dataset) -> dict[str, str]:
    """Extract PHI tag values from a parsed Dataset before stripping.

    Captures all tags in _PHI_TAGS plus StudyInstanceUID (needed for
    re-identification — the original UID is replaced during anonymisation).

    Returns a flat dict keyed by pydicom keyword (or hex tag string as fallback)
    with string-coerced values. Called before ds.walk() so the returned values
    contain the original identifiers. Tags not present are silently omitted.
    """
    phi: dict[str, str] = {}

    # StudyInstanceUID is replaced (not removed) in anonymise() — capture it
    # before replacement so it is available for re-identification.
    if hasattr(ds, "StudyInstanceUID") and ds.StudyInstanceUID:
        phi["StudyInstanceUID"] = str(ds.StudyInstanceUID)

    for tag in _PHI_TAGS:
        if tag not in ds:
            continue
        elem = ds[tag]
        key = elem.keyword if elem.keyword else f"{tag.group:04X},{tag.element:04X}"
        try:
            phi[key] = str(elem.value)
        except Exception:
            # Corrupt element value — log and skip rather than crash
            logger.warning("Could not stringify PHI element %s — skipping", tag)

    return phi


# ── Core anonymisation function ───────────────────────────────────────────────


def anonymise(
    raw_bytes: bytes,
    alias_patient_id: str,
    alias_study_uid: str,
    profile_config: dict[str, str] | None = None,
    base_profile: str | None = None,
    date_offset_days: int = 0,
) -> tuple[bytes, dict[str, str]]:
    """Strip PHI tags from DICOM bytes and replace identifiers with aliases.

    Steps (order is critical):
        1. Parse raw_bytes with dcmread().
        2. Extract PHI dict BEFORE any stripping (including StudyInstanceUID).
        3. Walk all elements and apply profile-driven tag actions.
        4. Remove all private (odd-group) tags — skipped for 'research' profile.
        5. Replace StudyInstanceUID with alias_study_uid.
        6. Regenerate SOPInstanceUID (each anonymised instance must be unique).
        7. Embed alias_patient_id in a DICOM_PLATFORM private block.
        8. Set PS3.15 compliance tags (0012,0062), (0012,0064).
        9. Serialise to bytes via save_as().

    Args:
        raw_bytes: Raw DICOM Part 10 file bytes.
        alias_patient_id: Alias identifier for this patient/study (UUID string).
        alias_study_uid: DICOM UID to replace StudyInstanceUID.
        profile_config: Mapping of lowercase hex tag address → action string.
            Tags in _PHI_TAGS not listed here default to 'remove'.
            Pass None or {} for Strict (Safe Harbor) behaviour — all _PHI_TAGS
            are removed and no date offsets are applied.
        base_profile: Profile type used for compliance code derivation and
            private tag retention decision. 'research' skips remove_private_tags().
        date_offset_days: Days to shift date tags for 'offset' action.
            Defaults to 0 (no shift).

    Returns:
        (anonymised_bytes, phi_dict) where phi_dict is the extracted PHI
        mapping (keyword → value string) captured before removal.

    Raises:
        pydicom.errors.InvalidDicomError: If raw_bytes is not valid DICOM.
    """
    effective_config: dict[str, str] = profile_config or {}

    ds = pydicom.dcmread(io.BytesIO(raw_bytes))

    # ── Step 2: Extract PHI (including StudyInstanceUID) before modification ──
    phi_dict = extract_phi(ds)

    # ── Step 3: Apply profile-driven tag actions ──────────────────────────────
    callback = _make_action_callback(effective_config, date_offset_days)
    ds.walk(callback)

    # ── Step 4: Remove all private (odd-group) tags ───────────────────────────
    # Research profile retains safe non-identifying vendor private tags (113111).
    if base_profile != "research":
        ds.remove_private_tags()

    # ── Step 5: Replace StudyInstanceUID with alias ───────────────────────────
    # Safe Harbor requires UID replacement (not deletion) to preserve study
    # correlation across series/instances within the same study.
    ds.StudyInstanceUID = alias_study_uid

    # ── Step 6: Regenerate SOPInstanceUID ────────────────────────────────────
    new_sop_uid = generate_uid()
    if hasattr(ds, "SOPInstanceUID"):
        ds.SOPInstanceUID = new_sop_uid
    if hasattr(ds, "file_meta") and hasattr(ds.file_meta, "MediaStorageSOPInstanceUID"):
        ds.file_meta.MediaStorageSOPInstanceUID = new_sop_uid

    # ── Step 7: Embed alias_patient_id in a private block ────────────────────
    # MUST come AFTER remove_private_tags() — any block added before would be
    # erased. The block survives in the anonymised file and is readable by the
    # third-party recipient for correlation with the alias ledger.
    block = ds.private_block(0x0009, _PRIVATE_BLOCK_CREATOR, create=True)
    block.add_new(0x01, "LO", alias_patient_id)

    # ── Step 8: Set PS3.15 compliance tags ───────────────────────────────────
    codes = _determine_compliance_codes(effective_config, base_profile)
    _set_compliance_tags(ds, codes)

    # ── Step 9: Serialise ────────────────────────────────────────────────────
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue(), phi_dict
