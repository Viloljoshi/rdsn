"""Tests for profile loading from the anon_profiles table.

Uses a mock db_factory to avoid DB dependency. Tests verify:
  - None profile_id returns ({}, None) immediately — no DB call
  - Found profile returns (tag_actions, base_profile) correctly
  - JSONB returned as str (non-standard driver) is JSON-decoded to dict
  - Missing profile (fetchone returns None) returns ({}, None)
  - DB exception returns ({}, None) and logs the error
"""

import json
from unittest.mock import MagicMock

import pytest

from anon_engine.profiles import load_profile


# ── Helpers ──────────────────────────────────────────────────────────────────


def _make_db_factory(fetchone_result=None, raise_on_cursor=False):
    """Build a db_factory mock.

    Returns a mock connection whose cursor().fetchone() returns fetchone_result.
    If raise_on_cursor is True, the cursor context manager raises RuntimeError
    to simulate a DB failure.
    """
    conn = MagicMock()
    cur = MagicMock()
    cur.__enter__ = lambda s: s
    cur.__exit__ = MagicMock(return_value=False)

    if raise_on_cursor:
        conn.cursor.side_effect = RuntimeError("DB connection failure")
    else:
        cur.fetchone.return_value = fetchone_result
        conn.cursor.return_value = cur

    def db_factory():
        return conn

    return db_factory, conn, cur


# ── None profile_id ───────────────────────────────────────────────────────────


def test_none_profile_id_returns_empty_strict():
    """profile_id=None immediately returns ({}, None) without touching the DB."""
    db_factory, conn, _ = _make_db_factory()

    tag_actions, base_profile = load_profile(db_factory, None)

    assert tag_actions == {}
    assert base_profile is None
    conn.cursor.assert_not_called()


# ── Found profile ─────────────────────────────────────────────────────────────


def test_load_strict_profile():
    """Strict preset returns tag_actions dict and base_profile='strict'."""
    expected_actions = {"00100010": "remove", "00100020": "remove", "00080050": "remove"}
    db_factory, _, _ = _make_db_factory(fetchone_result=(expected_actions, "strict"))

    tag_actions, base_profile = load_profile(db_factory, 1)

    assert tag_actions == expected_actions
    assert base_profile == "strict"


def test_load_ai_friendly_profile():
    """AI-Friendly preset returns keep actions for demographic tags."""
    expected_actions = {
        "00100040": "keep",
        "00101010": "keep",
        "00101020": "keep",
        "00101030": "keep",
        "00080020": "offset",
    }
    db_factory, _, _ = _make_db_factory(fetchone_result=(expected_actions, "ai_friendly"))

    tag_actions, base_profile = load_profile(db_factory, 2)

    assert tag_actions["00100040"] == "keep"
    assert tag_actions["00080020"] == "offset"
    assert base_profile == "ai_friendly"


def test_load_research_profile():
    """Research preset returns base_profile='research'."""
    db_factory, _, _ = _make_db_factory(
        fetchone_result=({"00100010": "remove"}, "research")
    )

    _, base_profile = load_profile(db_factory, 3)

    assert base_profile == "research"


def test_jsonb_as_string_is_decoded():
    """tag_actions returned as a JSON string (non-standard driver) is decoded to dict."""
    raw_json = json.dumps({"00100010": "remove", "00100020": "keep"})
    db_factory, _, _ = _make_db_factory(fetchone_result=(raw_json, "strict"))

    tag_actions, _ = load_profile(db_factory, 5)

    assert isinstance(tag_actions, dict)
    assert tag_actions["00100010"] == "remove"
    assert tag_actions["00100020"] == "keep"


def test_none_tag_actions_returns_empty_dict():
    """NULL tag_actions in DB (should not happen, but defensive) returns {}."""
    db_factory, _, _ = _make_db_factory(fetchone_result=(None, "strict"))

    tag_actions, base_profile = load_profile(db_factory, 7)

    assert tag_actions == {}
    assert base_profile == "strict"


# ── Missing profile ───────────────────────────────────────────────────────────


def test_missing_profile_id_returns_strict_fallback():
    """No row found for profile_id → ({}, None) fallback."""
    db_factory, _, _ = _make_db_factory(fetchone_result=None)

    tag_actions, base_profile = load_profile(db_factory, 999)

    assert tag_actions == {}
    assert base_profile is None


# ── DB error ──────────────────────────────────────────────────────────────────


def test_db_exception_returns_strict_fallback(caplog):
    """DB exception → ({}, None) fallback with exception logged."""
    import logging
    db_factory, _, _ = _make_db_factory(raise_on_cursor=True)

    with caplog.at_level(logging.ERROR, logger="anon_engine.profiles"):
        tag_actions, base_profile = load_profile(db_factory, 42)

    assert tag_actions == {}
    assert base_profile is None
    assert any("Failed to load profile" in r.message for r in caplog.records)
