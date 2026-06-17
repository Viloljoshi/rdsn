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
from pydicom.dataset import Dataset
from pydicom.sequence import Sequence
from pydicom.tag import Tag
from pydicom.uid import generate_uid

from .tags import _PHI_TAGS, _VR_DUMMY_VALUES, ps315_action_for

# Treat malformed private tags (odd byte length) as Unknown VR instead of
# raising BytesLengthException — some scanner vendors embed non-standard private
# elements (e.g. GE tag 0009,109D) pydicom cannot parse strictly. Set at module
# load, before any dcmread() call. (tags.py sets the same flag defensively.)
pydicom.config.convert_wrong_length_to_UN = True

logger = logging.getLogger(__name__)

# Private block creator name — stored in the DICOM file alongside alias elements
_PRIVATE_BLOCK_CREATOR = "DICOM_PLATFORM"


# ── Tag action helpers ────────────────────────────────────────────────────────


def _offset_da(da_str: str, days: int) -> str:
    """Shift a DICOM DA value (YYYYMMDD) by the given number of days.

    Raises ValueError or IndexError if da_str is not parseable as YYYYMMDD.
    Callers must catch the exception and delete the element rather than writing
    through an unparsed value that may still contain PHI.
    """
    original = date(int(da_str[:4]), int(da_str[4:6]), int(da_str[6:8]))
    shifted = original + timedelta(days=days)
    return shifted.strftime("%Y%m%d")


def _offset_dt(dt_str: str, days: int) -> str:
    """Shift the date portion of a DICOM DT string by the given number of days."""
    if len(dt_str) < 8:
        return dt_str
    date_part = _offset_da(dt_str[:8], days)
    return date_part + dt_str[8:]


def _apply_date_offset(ds: Dataset, element: Any, days: int) -> None:
    """Apply date offset in place for DA/DT; fall back to remove for other VRs."""
    vr = element.VR
    if vr not in ("DA", "DT"):
        # 'offset' applied to a non-date tag: default to remove
        del ds[element.tag]
        return
    try:
        if vr == "DA":
            element.value = _offset_da(str(element.value), days)
        else:
            element.value = _offset_dt(str(element.value), days)
    except Exception:
        # Corrupt or unparseable value — remove rather than leave as-is
        del ds[element.tag]


def _apply_replace(ds: Dataset, element: Any) -> None:
    """Replace element value with a VR-appropriate dummy; remove if VR unknown.

    This is the PS3.15 **D** action (dummy): a non-zero, VR-appropriate value.
    """
    vr = element.VR
    if vr == "UI":
        element.value = generate_uid()
    elif vr == "SQ":
        element.value = []
    elif vr in _VR_DUMMY_VALUES:
        element.value = _VR_DUMMY_VALUES[vr]
    else:
        del ds[element.tag]


def _apply_blank(ds: Dataset, element: Any) -> None:
    """PS3.15 **Z** action: replace with a zero-length / empty value, keeping the
    element present. Numeric/binary VRs that can't be empty fall back to a zero
    dummy; sequences become empty; unknown VRs are removed to be safe."""
    vr = element.VR
    if vr == "SQ":
        element.value = []
    elif vr in ("UI", "UL", "US", "SL", "SS", "FL", "FD", "IS", "DS", "AT"):
        # These can't carry an empty string cleanly — zero them via the dummy map.
        element.value = _VR_DUMMY_VALUES.get(vr, 0)
    else:
        try:
            element.value = ""  # PN/LO/SH/DA/TM/CS/ST/LT/UT… → empty string
        except Exception:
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
    "00100030",  # PatientBirthDate — DA VR only; TM tags excluded
})

# Patient characteristics tags used to detect whether 113108 should be asserted
_DEMO_TAGS_HEX: frozenset[str] = frozenset({
    "00101010",  # PatientAge
    "00101020",  # PatientSize
    "00101030",  # PatientWeight
    "00100040",  # PatientSex
})
# Guard: every tag in _DEMO_TAGS_HEX must also be in _PHI_TAGS so that absence
# from profile_config defaults to 'remove' rather than silently passing through.
assert all(
    Tag(int(h[:4], 16), int(h[4:], 16)) in _PHI_TAGS for h in _DEMO_TAGS_HEX
), "DEMO_TAGS_HEX/PHI_TAGS drift — a tag in _DEMO_TAGS_HEX is missing from _PHI_TAGS"


def _determine_compliance_codes(
    profile_config: dict[str, str],
    base_profile: str | None,
    ds: Dataset | None = None,
) -> list[str]:
    """Derive applicable PS3.15 compliance codes from the active profile.

    113100 (Basic Profile) is always included.
    113106 (Retain Longitudinal Temporal Info — Modified Dates) is asserted only
    when at least one date tag is configured with 'offset' AND was actually present
    in ds. Pass ds (before the walk) to avoid asserting 113106 when the configured
    tags were absent from the actual DICOM file. When ds is None the presence check
    is skipped (for direct unit-test calls without a dataset).
    113108 (Retain Patient Characteristics) is asserted when all four demographic
    tags (age, size, weight, sex) are configured with 'keep' action.
    113111 (Retain Safe Private) is asserted only for 'research' base_profile.
    """
    codes = ["113100"]

    if any(
        profile_config.get(t) == "offset"
        and (ds is None or Tag(int(t[:4], 16), int(t[4:], 16)) in ds)
        for t in _DATE_TAGS_HEX
    ):
        codes.append("113106")

    if all(profile_config.get(t) == "keep" for t in _DEMO_TAGS_HEX):
        codes.append("113108")

    if base_profile == "research":
        codes.append("113111")

    return codes


def compliance_codes(profile_config: dict[str, str], base_profile: str | None) -> list[str]:
    """Public: the PS3.15 de-identification codes a profile asserts (non-PHI).

    Surfaced for the dashboard's anonymisation summary. Derived from the profile's
    intent (no dataset needed): 113100 always, 113106 when dates are offset, 113108
    when all four patient-characteristic tags are kept, 113111 for the research base.
    """
    return _determine_compliance_codes(profile_config, base_profile, None)


def compliance_meaning(code: str) -> str:
    """Human-readable meaning for a PS3.15 de-identification code."""
    return _CODE_MEANINGS.get(code, code)


def _set_compliance_tags(ds: Dataset, codes: list[str]) -> None:
    """Set (0012,0062) PatientIdentityRemoved and (0012,0064) deidentification codes."""
    ds.PatientIdentityRemoved = "YES"  # (0012,0062) CS

    seq_items = []
    for code in codes:
        item = Dataset()
        item.CodeValue = code                              # (0008,0100) SH
        item.CodingSchemeDesignator = "DCM"               # (0008,0102) SH
        item.CodeMeaning = _CODE_MEANINGS.get(code, code)  # (0008,0104) LO
        seq_items.append(item)

    ds.DeidentificationMethodCodeSequence = Sequence(seq_items)  # (0012,0064) SQ


# ── Walk callback factory ─────────────────────────────────────────────────────

# Profile (operator) action vocabulary — what the dashboard/profile editor writes.
# 'blank' exposes the PS3.15 Z action (present-but-empty); the rest map directly.
_VALID_ACTIONS: frozenset[str] = frozenset({"keep", "remove", "blank", "replace", "offset"})

# Map a PS3.15 baseline action → the dispatch performed by the walk callback.
# The profile may OVERRIDE this per-tag using the operator vocabulary above.
_PS315_DISPATCH = {
    "remove": "remove",
    "blank": "blank",
    "dummy": "replace",     # D → VR-appropriate dummy (our _apply_replace)
    "remap_uid": "replace",  # U → _apply_replace regenerates UI VRs
}


def _make_action_callback(
    profile_config: dict[str, str],
    date_offset_days: int,
) -> Callable[[Dataset, Any], None]:
    """Return a ds.walk() callback applying the full PS3.15 Table E.1-1 baseline,
    with per-tag profile overrides.

    Decision logic per element:
      1. Resolve the **effective action**:
         • If the tag is listed in ``profile_config`` → use that operator action
           (keep / remove / replace / offset) — the profile OVERRIDES the baseline.
         • Else if the tag is governed by PS3.15 (exact or repeating-group range)
           → use the standard's action (remove / blank / dummy / remap_uid).
         • Else → leave untouched (non-PHI technical tag).
      2. Dispatch: keep (no-op) / remove (delete) / blank (empty) /
         replace (VR dummy or new UID) / offset (date shift).

    Args:
        profile_config: Mapping of lowercase hex tag address → operator action.
        date_offset_days: Days to shift date tags when action is 'offset'.
    """
    def callback(ds: Dataset, element: Any) -> None:
        tag = element.tag
        tag_hex = f"{tag.group:04x}{tag.element:04x}"

        if tag_hex in profile_config:
            action = profile_config[tag_hex]  # operator override wins
        else:
            baseline = ps315_action_for(tag)  # full PS3.15 table (incl. ranges)
            if baseline is None:
                return  # not PHI per the standard, and not overridden
            action = _PS315_DISPATCH.get(baseline, "remove")

        if action == "keep":
            return
        elif action == "blank":
            _apply_blank(ds, element)
        elif action == "replace":
            _apply_replace(ds, element)
        elif action == "offset":
            _apply_date_offset(ds, element, date_offset_days)
        else:
            # 'remove' or any unrecognised action → delete (safety floor)
            del ds[element.tag]

    return callback


# ── PHI extraction ────────────────────────────────────────────────────────────


def extract_phi(ds: Dataset) -> dict[str, str]:
    """Extract PHI tag values from a parsed Dataset before stripping.

    Captures only PS3.15 tags that are **actually present with a non-empty value**
    in this study (plus StudyInstanceUID, needed for re-identification). Tags that
    are absent — or present but empty (some scanners send blank elements) — are
    omitted, so the ledger records only the identifiers this study really carried
    and ``rshield ledger show`` displays only meaningful original→alias mappings
    instead of hundreds of empty "removed" rows.

    Returns a flat dict keyed by pydicom keyword (or hex tag string as fallback)
    with string-coerced values. Called before ds.walk() so values are the
    originals.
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
        # Skip present-but-empty elements — they carry no PHI and would otherwise
        # clutter the ledger with blank rows.
        value = elem.value
        if value is None or (isinstance(value, (str, bytes, list, tuple)) and len(value) == 0):
            continue
        if str(value).strip() == "":
            continue
        key = elem.keyword if elem.keyword else f"{tag.group:04x}{tag.element:04x}"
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

    # Warn on unrecognised action values — they fall back to 'remove' in the walk
    if effective_config:
        invalid = {v for v in effective_config.values() if v not in _VALID_ACTIONS}
        if invalid:
            logger.warning(
                "profile_config contains unrecognised action(s) %s — treating as 'remove'",
                invalid,
            )

    ds = pydicom.dcmread(io.BytesIO(raw_bytes))

    # ── Step 2: Extract PHI (including StudyInstanceUID) before modification ──
    phi_dict = extract_phi(ds)

    # Determine compliance codes while original tags are still present in ds.
    # _determine_compliance_codes checks tag presence for 113106 accuracy; must
    # be called before the walk strips/offsets those tags.
    codes = _determine_compliance_codes(effective_config, base_profile, ds)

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
    _set_compliance_tags(ds, codes)

    # ── Step 9: Serialise ────────────────────────────────────────────────────
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue(), phi_dict
