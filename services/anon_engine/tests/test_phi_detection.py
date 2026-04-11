"""Tests for modality-based PHI-flag detection and review dispatch (Unit 6).

Tests _dispatch_after_anonymised() and _PHI_FLAGGED_MODALITIES to verify that:
  - US/SC/NM studies with a matched rule go to pending_review (not forwarding)
  - CT/MR studies with a matched rule go directly to forwarding
  - Studies without a matched rule fall back to auto-send (no forward_jobs)
"""

import json
from contextlib import contextmanager
from unittest.mock import MagicMock, call

import pytest

from anon_engine.main import _dispatch_after_anonymised, _PHI_FLAGGED_MODALITIES

ORG_ID = "demo-org"
STUDY_UID = "1.2.3.4.5.6"
ALIAS_ID = "550e8400-e29b-41d4-a716-446655440000"
RULE_ID = 7
DEST_ID = 42


def _make_conn(rowcount: int = 1) -> MagicMock:
    cursor = MagicMock()
    cursor.rowcount = rowcount
    cursor.fetchone.return_value = ("off",)  # auto_send_mode = off
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    conn = MagicMock()
    conn.cursor.return_value = cursor
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    return conn


def _db_factory(conn: MagicMock):
    return lambda: conn


# ── PHI_FLAGGED_MODALITIES constant ──────────────────────────────────────────


def test_phi_flagged_modalities_contains_us_sc_nm():
    """US, SC, NM must all be in the flagged set."""
    assert "US" in _PHI_FLAGGED_MODALITIES
    assert "SC" in _PHI_FLAGGED_MODALITIES
    assert "NM" in _PHI_FLAGGED_MODALITIES


def test_phi_flagged_modalities_excludes_ct_mr():
    """CT and MR must NOT be in the flagged set."""
    assert "CT" not in _PHI_FLAGGED_MODALITIES
    assert "MR" not in _PHI_FLAGGED_MODALITIES


# ── _dispatch_after_anonymised — rule matched, PHI-flagged modality ───────────


@pytest.mark.parametrize("modality", ["US", "SC", "NM"])
def test_dispatch_sets_pending_review_for_flagged_modalities(modality):
    """US/SC/NM with matched rule → pending_review, no forward_job enqueued."""
    conn = _make_conn()
    rdb = MagicMock()

    _dispatch_after_anonymised(
        org_id=ORG_ID,
        study_uid=STUDY_UID,
        alias_id=ALIAS_ID,
        matched_rule_id=RULE_ID,
        matched_destination_id=DEST_ID,
        modality=modality,
        redis_client=rdb,
        db_factory=_db_factory(conn),
    )

    # DB updated with pending_review status
    executed_sql = conn.cursor.return_value.execute.call_args.args[0]
    executed_params = conn.cursor.return_value.execute.call_args.args[1]
    assert "UPDATE studies" in executed_sql
    assert "pending_review" in str(executed_params)

    # No forward_job enqueued
    rdb.rpush.assert_not_called()


def test_dispatch_uses_case_insensitive_modality_check():
    """Lowercase 'us' is still treated as flagged (uppercase comparison)."""
    conn = _make_conn()
    rdb = MagicMock()

    _dispatch_after_anonymised(
        org_id=ORG_ID,
        study_uid=STUDY_UID,
        alias_id=ALIAS_ID,
        matched_rule_id=RULE_ID,
        matched_destination_id=DEST_ID,
        modality="us",
        redis_client=rdb,
        db_factory=_db_factory(conn),
    )

    rdb.rpush.assert_not_called()
    executed_params = conn.cursor.return_value.execute.call_args.args[1]
    assert "pending_review" in str(executed_params)


# ── _dispatch_after_anonymised — rule matched, safe modality ──────────────────


@pytest.mark.parametrize("modality", ["CT", "MR", "DX", "CR", "PT"])
def test_dispatch_enqueues_forward_job_for_safe_modalities(modality):
    """CT/MR/DX/CR/PT with matched rule → forward_job enqueued, status forwarding."""
    conn = _make_conn()
    rdb = MagicMock()

    _dispatch_after_anonymised(
        org_id=ORG_ID,
        study_uid=STUDY_UID,
        alias_id=ALIAS_ID,
        matched_rule_id=RULE_ID,
        matched_destination_id=DEST_ID,
        modality=modality,
        redis_client=rdb,
        db_factory=_db_factory(conn),
    )

    rdb.rpush.assert_called_once()
    queue_name, raw_payload = rdb.rpush.call_args.args
    job = json.loads(raw_payload)
    assert job["alias_id"] == ALIAS_ID
    assert job["destination_id"] == DEST_ID

    executed_sql = conn.cursor.return_value.execute.call_args.args[0]
    executed_params = conn.cursor.return_value.execute.call_args.args[1]
    assert "UPDATE studies" in executed_sql
    assert "forwarding" in str(executed_params)


# ── _dispatch_after_anonymised — no rule matched ──────────────────────────────


def test_dispatch_falls_back_to_auto_send_when_no_rule_matched():
    """No matched rule → auto_send path, no forward_job."""
    conn = _make_conn()
    rdb = MagicMock()

    _dispatch_after_anonymised(
        org_id=ORG_ID,
        study_uid=STUDY_UID,
        alias_id=ALIAS_ID,
        matched_rule_id=None,
        matched_destination_id=None,
        modality="US",  # even US: no rule → no pending_review
        redis_client=rdb,
        db_factory=_db_factory(conn),
    )

    # No forward_job
    rdb.rpush.assert_not_called()


def test_dispatch_none_modality_with_matched_rule_enqueues_forward_job():
    """None modality (unknown/not stored) with matched rule → forwarding (not flagged)."""
    conn = _make_conn()
    rdb = MagicMock()

    _dispatch_after_anonymised(
        org_id=ORG_ID,
        study_uid=STUDY_UID,
        alias_id=ALIAS_ID,
        matched_rule_id=RULE_ID,
        matched_destination_id=DEST_ID,
        modality=None,
        redis_client=rdb,
        db_factory=_db_factory(conn),
    )

    rdb.rpush.assert_called_once()
