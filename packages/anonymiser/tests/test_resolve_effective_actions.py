"""Unit tests for resolve_effective_actions — the display resolver used by
`rshield profiles show`. Verifies it mirrors the PS3.15 baseline and that
profile overrides win, without re-running the anonymisation walk."""

from radiantshield_anonymiser import ResolvedAction, resolve_effective_actions
from radiantshield_anonymiser.tags import PS315_ACTION

_PATIENT_NAME = "00100010"


def _by_hex(rows):
    return {r.tag_hex: r for r in rows}


def test_strict_base_covers_full_table_with_baseline_actions():
    rows = resolve_effective_actions()  # no overrides == strict base
    # One row per enumerated PS3.15 tag.
    assert len(rows) == len(PS315_ACTION)
    by_hex = _by_hex(rows)
    # Baseline action matches the table, and nothing is marked overridden.
    pn = by_hex[_PATIENT_NAME]
    assert pn.keyword == "PatientName"
    assert pn.action == PS315_ACTION[next(t for t in PS315_ACTION if f"{t.group:04x}{t.element:04x}" == _PATIENT_NAME)]
    assert pn.overridden is False
    assert all(not r.overridden for r in rows)


def test_profile_override_wins_and_is_flagged():
    rows = resolve_effective_actions({_PATIENT_NAME: "keep"})
    pn = _by_hex(rows)[_PATIENT_NAME]
    assert pn.action == "keep"
    assert pn.overridden is True
    # Non-overridden tags keep their baseline + flag.
    others = [r for r in rows if r.tag_hex != _PATIENT_NAME]
    assert all(not r.overridden for r in others)


def test_override_is_case_insensitive_on_tag_hex():
    rows = resolve_effective_actions({"00100010".upper(): "remove"})
    assert _by_hex(rows)[_PATIENT_NAME].overridden is True


def test_operator_added_non_table_tag_appears_as_override():
    # A tag not in PS3.15 Table E.1-1 (private group) added by an operator.
    custom = "00090001"
    rows = resolve_effective_actions({custom: "remove"})
    by_hex = _by_hex(rows)
    assert custom in by_hex
    assert by_hex[custom].overridden is True
    assert len(rows) == len(PS315_ACTION) + 1


def test_conditional_flag_surfaced():
    rows = resolve_effective_actions()
    assert any(r.conditional for r in rows)  # table has conditional tags
    assert all(isinstance(r, ResolvedAction) for r in rows)


def test_rows_sorted_by_tag():
    rows = resolve_effective_actions()
    hexes = [r.tag_hex for r in rows]
    assert hexes == sorted(hexes)
