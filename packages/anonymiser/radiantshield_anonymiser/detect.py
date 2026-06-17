"""Scored dummy-value detection — decides whether a DICOM value is real PHI,
a placeholder dummy, or ambiguous.

This is the single audited copy of the heuristic, shared by:
  * the edge CLI Assurance Gate (verify someone else's anonymised output)
  * the anon engine's post-anonymisation self-check (optional)

Design principles
-----------------
1. **A dummy-looking value is never proof of clean anonymisation.** Only the
   PS3.15 compliance flag asserts that. A detected dummy is at most ``suspicious``.
2. **Never leak real PHI into reasons.** A reason string may quote a value ONLY
   when that value matched a known-dummy pattern (dummies are safe to log). Any
   branch that can still resolve to real PHI must describe the value, never quote it.
3. **Bias toward false-positive over false-negative.** When uncertain, lean
   ``suspicious`` rather than ``clean`` — a false-negative is a HIPAA violation.
4. **Dispatch by VR, not a hardcoded tag list** — so every name/date/ID field is
   covered, including private and deeply-nested ones.

Scoring scale (per value)::

    score >= SCORE_DUMMY (6)   → high-confidence dummy placeholder
    score >= SCORE_MAYBE (3)   → probable dummy (lower confidence)
    score <  SCORE_MAYBE       → looks like real content → treat as PHI

Public API::

    score_value(value, vr=, keyword=) -> ValueVerdict
    classify_dataset(ds) -> DatasetVerdict
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

SCORE_DUMMY = 6   # high-confidence placeholder
SCORE_MAYBE = 3   # ambiguous → suspicious at lower confidence

# VR groups we apply field-aware rules to.
_NAME_VRS = frozenset({"PN"})
_DATE_VRS = frozenset({"DA", "DT"})
_ID_VRS   = frozenset({"IS", "DS"})  # numeric strings (IDs, accession-like)
_TEXT_VRS = frozenset({"LO", "SH", "ST", "LT", "UT", "CS", "UC"})
_UID_VRS  = frozenset({"UI"})

# Keywords that are ID-like regardless of VR (PatientID is LO, AccessionNumber SH).
_ID_KEYWORDS = frozenset({
    "PatientID", "AccessionNumber", "AdmissionID", "IssuerOfPatientID",
    "OtherPatientIDs", "StudyID", "RequestedProcedureID", "ScheduledProcedureStepID",
})


# ── Pattern data (externalised, operator-extensible) ──────────────────────────

@lru_cache(maxsize=1)
def _load_patterns() -> dict:
    path = Path(__file__).parent / "dummy_patterns.json"
    try:
        with path.open() as fh:
            data = json.load(fh)
    except Exception:
        data = {}
    return {
        "words":   frozenset(data.get("dummy_words", [])),
        "dates":   frozenset(data.get("dummy_dates", [])),
        "ids":     frozenset(data.get("dummy_ids", [])),
        "generic": frozenset(data.get("generic_name_words", [])),
    }


# ── Normalisation ─────────────────────────────────────────────────────────────

def _normalise_word(s: str) -> str:
    """Lowercase and strip all non-alphanumeric chars so 'A-N-O-N', 'anon.',
    'ANON_' all collapse to 'anon' for wordlist matching."""
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _is_repeated_char(s: str) -> bool:
    """True for placeholder fills like 'XXXX', '----', '****', 'zzzz' (len >= 2,
    single repeated non-space character)."""
    stripped = s.strip()
    if len(stripped) < 2:
        return False
    first = stripped[0]
    return first not in (" ",) and all(c == first for c in stripped)


# ── Result types ──────────────────────────────────────────────────────────────

@dataclass
class ValueVerdict:
    """Verdict for a single (possibly multi-valued) element value."""
    classification: str          # "phi" | "dummy" | "ambiguous" | "empty"
    score: int = 0
    # Reason is PHI-SAFE: never contains a raw value unless it matched a dummy pattern.
    reason: str = ""


@dataclass
class DatasetVerdict:
    """Aggregate verdict for a whole dataset."""
    state: str                   # "phi_present" | "suspicious" | "confirmed_clean"
    confidence: float = 1.0
    phi_indicators: list[str] = field(default_factory=list)        # PHI-safe labels
    suspicious_indicators: list[str] = field(default_factory=list)  # PHI-safe labels
    ps315_compliant: bool = False


# ── Per-value scoring ─────────────────────────────────────────────────────────

def _score_single(raw: str, vr: str | None, keyword: str | None) -> tuple[int, str, bool]:
    """Score one scalar value. Returns (score, reason, reason_quotes_value).

    reason_quotes_value is True only when the reason embeds the raw value — which
    is safe ONLY for confirmed dummy matches. The caller relies on this to decide
    whether the reason may be logged/transmitted.
    """
    v = raw.strip()
    if not v:
        return 0, "empty", False

    pats = _load_patterns()
    norm = _normalise_word(v)
    is_id_field = (keyword in _ID_KEYWORDS) or (vr in _ID_VRS)

    # Repeated-char fill (XXXX, ----) — safe to quote, unambiguous placeholder.
    if _is_repeated_char(v):
        return 8, f"repeated-character placeholder {v!r}", True

    # ── Date fields ───────────────────────────────────────────────────────────
    if vr in _DATE_VRS:
        date_digits = re.sub(r"\D", "", v)[:8]
        if date_digits in pats["dates"]:
            return 8, f"known dummy date {date_digits!r}", True
        m = re.match(r"(\d{4})\d{4}", date_digits)
        if m:
            year = int(m.group(1))
            # Birth dates: plausible 1900–today. Study/other dates: up to ~now.
            lo, hi = (1900, 2030)
            if keyword == "PatientBirthDate":
                hi = 2025
            if year < lo or year > hi:
                return 5, f"date year {year} outside plausible range", False
        return 0, "date looks plausible", False

    # ── Name fields (PN VR) ───────────────────────────────────────────────────
    if vr in _NAME_VRS:
        components = [c.strip() for c in v.split("^") if c.strip()]
        if len(components) >= 2:
            if all(_normalise_word(c) in pats["generic"] or _normalise_word(c) in pats["words"]
                   for c in components):
                # "ANONYMOUS^ANONYMOUS" etc. — the canonical anonymiser dummy name.
                return 6, f"all PN components are generic/placeholder words ({len(components)} parts)", False
            # Real structured name — strong negative signal.
            return -4, f"PN structure with {len(components)} real-looking components", False
        # Single component.
        # Check generic-words FIRST: a word that is both generic AND a dummy word
        # (e.g. "unknown") is ambiguous in a NAME field — it could be a real
        # surname — so we must not let the stronger dummy-word rule fire here.
        if norm in pats["generic"]:
            return 4, "single generic word in name field (could be a real surname)", False
        if norm in pats["words"]:
            return 7, f"placeholder word {v!r} in name field", True
        # Real-looking single token → lean PHI.
        return 1, "single-token name — treated as possible PHI", False

    # ── ID-like fields ────────────────────────────────────────────────────────
    if is_id_field:
        if norm in pats["ids"]:
            return 5, f"trivial/sequential ID value {v!r}", True  # downgraded (#9): MAYBE-level
        if norm in pats["words"]:
            return 8, f"placeholder word {v!r} in ID field", True
        if len(v) < 3:
            return 3, f"suspiciously short ID ({len(v)} chars)", False
        # Alphanumeric mix ≥4 chars → real-looking MRN/accession.
        if re.search(r"[A-Za-z]", v) and re.search(r"\d", v) and len(v) >= 4:
            return -3, "alphanumeric ID looks real", False
        return 0, "ID value present", False

    # ── UID fields ────────────────────────────────────────────────────────────
    if vr in _UID_VRS:
        # All-zero / trivial UID.
        if v == "0" or re.fullmatch(r"0(\.0)*", v):
            return 7, f"trivial UID {v!r}", True
        return 0, "UID present", False

    # ── Free text / generic fallback ──────────────────────────────────────────
    if norm in pats["words"]:
        return 6, f"known dummy placeholder {v!r}", True
    if norm in pats["ids"]:
        return 4, f"trivial numeric placeholder {v!r}", True
    if len(v) <= 2 and not v.isalpha():
        return 2, f"very short value ({len(v)} chars)", False
    return 0, "value present", False


def _classify(score: int, reason: str) -> str:
    """Map a score to a classification.

    empty           → the value was blank
    dummy           → high-confidence placeholder (score >= SCORE_DUMMY)
    ambiguous       → mid-range; could be a sloppy dummy OR real (SCORE_MAYBE..DUMMY)
    phi             → low score on a non-empty value → looks like real content
    """
    if reason == "empty":
        return "empty"
    if score >= SCORE_DUMMY:
        return "dummy"
    if score >= SCORE_MAYBE:
        return "ambiguous"
    return "phi"


_CLASS_RANK = {"phi": 0, "ambiguous": 1, "dummy": 2, "empty": 3}


def score_value(value: object, vr: str | None = None, keyword: str | None = None) -> ValueVerdict:
    """Score a DICOM element value (scalar or multi-valued). Worst component wins.

    Handles pydicom PersonName, MultiValue, plain str/num. Never raises.
    The returned ``reason`` is PHI-safe: it quotes the raw value only when that
    value matched a known-dummy pattern (dummies are safe to log).
    """
    # Multi-valued: iterate list/MultiValue directly; split str on backslash.
    if isinstance(value, (list, tuple)):
        parts = [str(p) for p in value]
    else:
        s = str(value)
        parts = s.split("\\") if "\\" in s else [s]

    worst: ValueVerdict | None = None
    for part in parts:
        score, reason, _quotes = _score_single(part, vr, keyword)
        if reason == "empty" and len(parts) > 1:
            continue  # ignore empty sub-values within a multi-valued element
        cand = ValueVerdict(classification=_classify(score, reason), score=score, reason=reason)
        if worst is None or _CLASS_RANK[cand.classification] < _CLASS_RANK[worst.classification]:
            worst = cand
    return worst or ValueVerdict(classification="empty", score=0, reason="empty")


# ── Dataset-level classification ──────────────────────────────────────────────

def _check_ps315_compliant(ds) -> bool:
    """True only if the dataset carries the full PS3.15 compliance assertion."""
    try:
        removed = str(getattr(ds, "PatientIdentityRemoved", "")).strip().upper()
        return removed == "YES" and hasattr(ds, "DeidentificationMethodCodeSequence")
    except Exception:
        return False


def classify_dataset(ds) -> DatasetVerdict:
    """Walk *ds* (recursing into sequences), score every PS3.15-governed element,
    and aggregate to a single dataset verdict.

    Dispatch is by VR (from the element itself), so name/date/ID/UID fields are
    covered uniformly whether they're top-level, private, or nested in a sequence.
    Only PS3.15-governed tags are scored (via ps315_action_for); non-PHI tags such
    as pixel spacing are ignored.

    Indicators are PHI-SAFE: each is "Keyword: <reason>", and reasons never embed a
    raw value unless it was a confirmed dummy.
    """
    from .tags import ps315_action_for  # local import: avoids cycle at module load

    compliant = _check_ps315_compliant(ds)
    phi_indicators: list[str] = []
    suspicious_indicators: list[str] = []
    seen: set[str] = set()  # dedupe by keyword

    def _visit(_dataset, element) -> None:  # noqa: ARG001 — ds.walk signature
        try:
            tag = element.tag
            # Skip group-length, pixel data, and non-PS3.15 tags.
            if tag.element == 0x0000 or tag == 0x7FE00010:
                return
            if ps315_action_for(tag) is None:
                return
            # remap_uid tags are structurally required; a remapped UID is compliant.
            if ps315_action_for(tag) == "remap_uid":
                return
            value = element.value
            if value is None or (hasattr(value, "__len__") and len(value) == 0):
                return  # blanked/absent → compliant, not a leak
            keyword = element.keyword or str(tag)
            if keyword in seen:
                return
            vr = getattr(element, "VR", None)
            verdict = score_value(value, vr=vr, keyword=keyword)
            if verdict.classification == "phi":
                seen.add(keyword)
                phi_indicators.append(f"{keyword}: real-looking value [redacted]")
            elif verdict.classification in ("dummy", "ambiguous"):
                seen.add(keyword)
                suspicious_indicators.append(f"{keyword}: {verdict.reason}")
        except Exception:
            return  # never let one bad element abort the whole scan

    try:
        ds.walk(_visit)
    except Exception:
        # If walk itself fails, fall back to top-level iteration.
        for element in ds:
            _visit(ds, element)

    # Aggregate: worst wins.
    if phi_indicators:
        return DatasetVerdict(
            state="phi_present",
            confidence=0.95,
            phi_indicators=phi_indicators,
            suspicious_indicators=suspicious_indicators,
            ps315_compliant=compliant,
        )
    if suspicious_indicators:
        return DatasetVerdict(
            state="suspicious",
            confidence=0.80 if compliant else 0.70,
            suspicious_indicators=suspicious_indicators,
            ps315_compliant=compliant,
        )
    if compliant:
        return DatasetVerdict(state="confirmed_clean", confidence=0.97, ps315_compliant=True)
    return DatasetVerdict(
        state="confirmed_clean",
        confidence=0.75,
        suspicious_indicators=["no PS3.15 compliance flag — clean by absence, not assertion"],
        ps315_compliant=False,
    )
