"""PS3.15 PHI presence checkers.

Two functions, both reading against the single tag set in ``tags.py``:

* ``validate_phi_removed(anon_bytes)`` — strict post-anonymisation gate. Returns
  the keywords of any PS3.15 "remove" tag still present at the top level (minus
  any legitimately retained by an asserted compliance option). Empty = clean.
* ``assess_phi_tags(dcm_bytes, strict=)`` — assurance gate. ``strict=True`` flags
  any PS3.15 tag present; ``strict=False`` applies 3-tier logic (absent → clean,
  empty/dummy → warning, real value → violation) and also recurses into sequences.
"""

import io
import logging
from dataclasses import dataclass, field

import pydicom
from pydicom.tag import Tag

from .tags import PS315_ACTION, _is_dummy_value, _PS315_REMOVE_TAGS

# Allow malformed-length tags to be read as UN rather than raising
pydicom.config.convert_wrong_length_to_UN = True

logger = logging.getLogger(__name__)


# ── Post-anonymisation strict gate ────────────────────────────────────────────

_DEMO_TAGS: frozenset[Tag] = frozenset(
    Tag(int(h[:4], 16), int(h[4:], 16)) for h in {"00101010", "00101020", "00101030", "00100040"}
)
_CODE_113108 = "113108"  # DICOM Retain Patient Characteristics option


def _has_retain_characteristics(ds) -> bool:
    """Return True if the dataset asserts the 113108 Retain Patient Characteristics option."""
    seq = getattr(ds, "DeidentificationMethodCodeSequence", None)
    if not seq:
        return False
    return any(getattr(item, "CodeValue", None) == _CODE_113108 for item in seq)


def _is_empty_value(value: object) -> bool:
    """True if *value* is empty: None, an empty string, or an empty container
    (list/tuple/bytes/pydicom Sequence). Numeric scalars are never 'empty'."""
    if value is None:
        return True
    if isinstance(value, (int, float)):
        return False
    try:
        return len(value) == 0  # str, bytes, list, tuple, Sequence …
    except TypeError:
        return str(value).strip() == ""


def _is_value_cleared(value: object) -> bool:
    """A PS3.15 tag is satisfied (not a violation) when its value has been cleared:
    empty (Z/blank action) or a known dummy (D action). A real value is a violation."""
    if _is_empty_value(value):
        return True
    return _is_dummy_value(value)


def validate_phi_removed(anonymised_bytes: bytes) -> list[str]:
    """Verify PS3.15 PHI tags have been removed from anonymised DICOM bytes.

    Reads the dataset (skipping pixel data) and checks each PS3.15 tag. A tag is a
    violation only if it is present **and still holds a real value** — a
    *blanked* (empty) or *dummy* value is PS3.15-compliant (the Z and D actions
    legitimately leave the element present), so it is NOT a violation. Tags
    permitted by an asserted compliance option are excluded — 113108 (Retain
    Patient Characteristics) legitimately keeps PatientAge/Sex/Size/Weight.

    Returns a sorted list of remaining keyword names (empty = clean). Only
    top-level tags are checked; sequence items are governed by the anonymise()
    walk, not this post-hoc check.

    Raises:
        pydicom.errors.InvalidDicomError: If the bytes are not valid DICOM.
    """
    ds = pydicom.dcmread(io.BytesIO(anonymised_bytes), stop_before_pixels=True)
    retain_chars = _has_retain_characteristics(ds)
    violations = [
        keyword
        for tag, keyword in _PS315_REMOVE_TAGS.items()
        if tag in ds
        and not (retain_chars and tag in _DEMO_TAGS)
        # remap_uid (U) tags are structurally required and replaced with a fresh
        # UID by anonymise() — a present, remapped UID is compliant, not a leak.
        and PS315_ACTION.get(tag) != "remap_uid"
        and not _is_value_cleared(ds[tag].value)
    ]
    violations.sort()
    if violations:
        logger.warning("PS3.15 validation: %d PHI tag(s) remain: %s", len(violations), violations)
    return violations


# ── Assurance assessment (3-tier) ─────────────────────────────────────────────


@dataclass
class AssessmentResult:
    """Result of a PS3.15 PHI assessment.

    Attributes:
        violations: PS3.15 tag keywords that contain real PHI content.
        warnings:   PS3.15 tag keywords present but holding empty/dummy values
                    (only populated in non-strict mode).
        private_tag_groups: Hex group IDs (e.g. "0x0009") of any private tag
                            groups found in the dataset.
        pixel_checked: Whether burnt-in pixel OCR actually ran (needs the optional
                       OCR deps; False where they're absent or no check requested).
        pixel_phi_regions: Count of burnt-in text regions judged to be PHI/PII.
        pixel_note: Why the pixel check didn't run, when applicable.
    """

    violations: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    private_tag_groups: list[str] = field(default_factory=list)
    # Burnt-in pixel PHI (non-PHI counts only).
    pixel_checked: bool = False
    pixel_phi_regions: int = 0
    pixel_note: str | None = None

    @property
    def has_phi(self) -> bool:
        """True if the gate found PHI anywhere — metadata violations OR burnt-in
        pixels. Use this as the single 'block?' signal for a complete check."""
        return bool(self.violations) or self.pixel_phi_regions > 0


def assess_phi_tags(
    dcm_bytes: bytes, strict: bool = True, *, check_pixels: bool = True, phi: dict | None = None
) -> AssessmentResult:
    """Assess PS3.15 PHI presence in DICOM bytes.

    Args:
        dcm_bytes: Raw bytes of a DICOM file (Part 10 or raw dataset).
        strict:    When True (default), any PS3.15 tag present is a violation.
                   When False, applies the 3-tier assurance gate logic:
                   absent → clean, empty/dummy → warning, real value → violation.

    Returns:
        :class:`AssessmentResult` with sorted lists.

    Raises:
        pydicom.errors.InvalidDicomError: If the bytes are not valid DICOM.
    """
    ds = pydicom.dcmread(io.BytesIO(dcm_bytes), stop_before_pixels=True)

    violations_set: set[str] = set()
    warnings_set: set[str] = set()
    private_groups: set[str] = set()

    # Recurse into sequences via ds.walk(); sets avoid double-counting a keyword
    # that appears at both top level and inside a sequence item.
    def _check_elem(ds_inner: object, element: object) -> None:  # noqa: ARG001
        tag = element.tag  # type: ignore[attr-defined]
        keyword = _PS315_REMOVE_TAGS.get(tag)
        if keyword is None:
            return
        # remap_uid (U) tags are structurally required and replaced with a fresh
        # UID by anonymise() — a present, remapped UID is compliant, never a leak.
        # Exempt them so the strict gate doesn't false-positive on every UID.
        if PS315_ACTION.get(tag) == "remap_uid":
            return
        value = element.value  # type: ignore[attr-defined]
        if strict:
            # Strict assurance contract: a PS3.15 tag present AT ALL is a violation
            # (used to verify a vendor sent a truly clean, tag-absent file).
            violations_set.add(keyword)
        else:
            if _is_empty_value(value):
                # Empty value or empty sequence — cleared, not a leak.
                warnings_set.add(keyword)
            elif _is_dummy_value(value):
                warnings_set.add(keyword)
            else:
                violations_set.add(keyword)

    ds.walk(_check_elem)

    for elem in ds:
        if elem.tag.is_private:
            private_groups.add(hex(elem.tag.group))

    result = AssessmentResult(
        violations=sorted(violations_set),
        warnings=sorted(warnings_set),
        private_tag_groups=sorted(private_groups),
    )

    # Burnt-in PIXEL PHI. The gate always attempts this; it runs OCR wherever the
    # optional deps are present (the edge) and records a clear note where they are
    # not (e.g. cloud services), so 'no burnt-in PHI' is never confused with
    # 'could not look'. Imported lazily so the lean core stays dependency-free.
    if check_pixels:
        try:
            from .pixel_redact import assess_pixel_phi
            pa = assess_pixel_phi(dcm_bytes, phi=phi)
            result.pixel_checked = pa.checked
            result.pixel_phi_regions = pa.phi_regions
            result.pixel_note = pa.skipped_reason
        except Exception as exc:  # noqa: BLE001 — never let pixel-check crash the gate
            result.pixel_checked = False
            result.pixel_note = f"pixel check error: {exc}"

    return result
