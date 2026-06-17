"""PS3.15 tag sets + VR dummy values — the single source of truth.

The PHI tag set is the **full PS3.15 Table E.1-1 (DICOM 2024b) Basic Application
Level Confidentiality Profile** — ~600 attributes, each carrying its standard
action (``remove`` / ``blank`` / ``dummy`` / ``remap_uid``). The table itself
lives in the generated module :mod:`ps315_table` (regenerate via
``scripts/gen_ps315_table.py``); this module derives the runtime structures the
engine and validation use from it, so the anonymisation set, the validation set,
the action map, and the dashboard tag list can never drift.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pydicom
from pydicom.tag import Tag

from .ps315_table import PS315_RANGES, PS315_TABLE

# Treat malformed private tags (odd byte length) as Unknown VR instead of
# raising — some scanner vendors embed non-standard private elements.
pydicom.config.convert_wrong_length_to_UN = True

# ── PS3.15 E.1-1 Basic Confidentiality Profile — full action-coded table ─────
# Built from the generated PS315_TABLE. Each tag maps to a PS3.15 action:
#   remove     (X) delete entirely
#   blank      (Z) replace with a zero-length / empty value
#   dummy      (D) replace with a non-zero VR-appropriate dummy
#   remap_uid  (U) replace UID with a consistently remapped one
# ``conditional`` tags may have their action softened by a retain option.
PS315_ACTION: dict[Tag, str] = {
    Tag(int(h[:4], 16), int(h[4:], 16)): v["action"] for h, v in PS315_TABLE.items()
}
PS315_CONDITIONAL: frozenset[Tag] = frozenset(
    Tag(int(h[:4], 16), int(h[4:], 16)) for h, v in PS315_TABLE.items() if v["conditional"]
)

# Tag → keyword (human-readable, for violation reports + the ledger view).
_PS315_KEYWORDS: dict[Tag, str] = {
    Tag(int(h[:4], 16), int(h[4:], 16)): (v["keyword"] or h) for h, v in PS315_TABLE.items()
}

# Back-compat: the curated "must be absent" map used by validation + reports. It
# is now the full table (any non-empty action means the original must not remain).
_PS315_REMOVE_TAGS: dict[Tag, str] = dict(_PS315_KEYWORDS)

# The full PHI set the engine extracts + validates against = every Table E.1-1 tag.
_PHI_TAGS: frozenset[Tag] = frozenset(PS315_ACTION)


def ps315_action_for(tag: Tag) -> str | None:
    """Return the PS3.15 action for *tag* (exact match first, then repeating-group
    ranges like 50xx/60xx), or None if the tag is not governed by the profile."""
    action = PS315_ACTION.get(tag)
    if action is not None:
        return action
    for r in PS315_RANGES:
        if (tag.group & r["group_mask"]) == r["group"] and (
            tag.element & r["elem_mask"]
        ) == r["elem"]:
            return r["action"]
    return None


# ── Effective-action resolution (for display: `rshield profiles show`) ─────────
@dataclass(frozen=True)
class ResolvedAction:
    """One tag's effective action under a profile, for display.

    ``action`` is the PS3.15 baseline (``remove``/``blank``/``dummy``/
    ``remap_uid``) unless the profile overrides it, in which case it is the
    operator action (``keep``/``remove``/``blank``/``replace``/``offset``).
    """

    tag_hex: str       # 8 hex digits, e.g. "00100010"
    keyword: str       # human keyword, e.g. "PatientName"
    action: str        # effective action (baseline or operator override)
    conditional: bool  # PS3.15 retain option may soften the baseline
    overridden: bool   # the profile overrode the baseline for this tag


def resolve_effective_actions(
    tag_actions: dict[str, str] | None = None,
) -> list[ResolvedAction]:
    """Resolve a profile's effective per-tag actions for display, sorted by tag.

    Mirrors :func:`anonymise._make_action_callback` precedence: a tag listed in
    *tag_actions* uses the operator override; otherwise the PS3.15 Table E.1-1
    baseline applies. Returns one entry per enumerated table tag, plus any
    operator-added tags not in the standard table.

    Note: the base profile does not change the enumerated per-tag actions —
    base-specific behaviour (research retains safe private tags) happens at
    anonymise time, not per Table E.1-1 tag — so it is not a parameter here.
    """
    overrides = {k.lower(): v for k, v in (tag_actions or {}).items()}
    seen: set[str] = set()
    out: list[ResolvedAction] = []

    for tag, baseline in PS315_ACTION.items():
        tag_hex = f"{tag.group:04x}{tag.element:04x}"
        seen.add(tag_hex)
        overridden = tag_hex in overrides
        out.append(
            ResolvedAction(
                tag_hex=tag_hex,
                keyword=_PS315_KEYWORDS.get(tag, tag_hex),
                action=overrides[tag_hex] if overridden else baseline,
                conditional=tag in PS315_CONDITIONAL,
                overridden=overridden,
            )
        )

    # Operator-added tags that aren't part of the standard table.
    from pydicom.datadict import keyword_for_tag

    for tag_hex, action in overrides.items():
        if tag_hex in seen:
            continue
        try:
            kw = keyword_for_tag(int(tag_hex, 16)) or tag_hex
        except Exception:
            kw = tag_hex
        out.append(ResolvedAction(tag_hex, kw, action, False, True))

    out.sort(key=lambda r: r.tag_hex)
    return out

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
