"""Tests for routing rule evaluation logic in the anon engine (Unit 3).

Tests:
  - _rule_matches: AND logic with empty/matching/non-matching conditions
  - _evaluate_routing_rules: first match wins, disabled rules skipped
  - _dispatch_after_anonymised: forward_jobs enqueued on match
  - _dispatch_after_anonymised: pending_review set for PHI-flagged modalities
  - _dispatch_after_anonymised: auto-send path when no rule matched
"""

import json
from unittest.mock import MagicMock, call, patch

import pytest

from anon_engine.main import (
    _PHI_FLAGGED_MODALITIES,
    _dispatch_after_anonymised,
    _evaluate_routing_rules,
    _rule_matches,
)
from shared.study_status import StudyStatus


# ── _rule_matches ─────────────────────────────────────────────────────────────


def test_rule_matches_empty_conditions():
    """Empty conditions match any study (catch-all rule)."""
    assert _rule_matches([], {"Modality": "CT"}) is True


def test_rule_matches_single_condition_match():
    """Single matching condition returns True."""
    conditions = [{"tag": "Modality", "value": "CT"}]
    assert _rule_matches(conditions, {"Modality": "CT"}) is True


def test_rule_matches_single_condition_no_match():
    """Single non-matching condition returns False."""
    conditions = [{"tag": "Modality", "value": "CT"}]
    assert _rule_matches(conditions, {"Modality": "MR"}) is False


def test_rule_matches_all_conditions_must_match():
    """All conditions must match (AND logic): one failure → False."""
    conditions = [
        {"tag": "Modality", "value": "CT"},
        {"tag": "BodyPartExamined", "value": "CHEST"},
    ]
    study_tags = {"Modality": "CT", "BodyPartExamined": "ABDOMEN"}
    assert _rule_matches(conditions, study_tags) is False


def test_rule_matches_and_logic_all_true():
    """All conditions match → True."""
    conditions = [
        {"tag": "Modality", "value": "CT"},
        {"tag": "BodyPartExamined", "value": "CHEST"},
    ]
    study_tags = {"Modality": "CT", "BodyPartExamined": "CHEST"}
    assert _rule_matches(conditions, study_tags) is True


def test_rule_matches_case_insensitive():
    """Comparison is case-insensitive."""
    conditions = [{"tag": "Modality", "value": "ct"}]
    assert _rule_matches(conditions, {"Modality": "CT"}) is True


def test_rule_matches_missing_tag_in_study():
    """Condition on a tag not stored in study returns False (no value = no match)."""
    conditions = [{"tag": "BodyPartExamined", "value": "CHEST"}]
    assert _rule_matches(conditions, {"Modality": "CT", "BodyPartExamined": None}) is False


def test_rule_matches_skips_malformed_conditions():
    """Malformed condition objects (missing keys) are skipped."""
    conditions = [{"tag": "Modality"}, {"value": "CT"}]  # both malformed
    # No well-formed conditions → behaves as empty → True
    assert _rule_matches(conditions, {"Modality": "CT"}) is True


# ── _rule_matches: multi-value Modality (OR logic) ───────────────────────────


def test_rule_matches_modality_array_matches_first_value():
    """Array Modality condition: study matches first value in list."""
    conditions = [{"tag": "Modality", "value": ["CT", "MR"]}]
    assert _rule_matches(conditions, {"Modality": "CT"}) is True


def test_rule_matches_modality_array_matches_second_value():
    """Array Modality condition: study matches second value in list."""
    conditions = [{"tag": "Modality", "value": ["CT", "MR"]}]
    assert _rule_matches(conditions, {"Modality": "MR"}) is True


def test_rule_matches_modality_array_no_match():
    """Array Modality condition: study does not match any value."""
    conditions = [{"tag": "Modality", "value": ["CT", "MR"]}]
    assert _rule_matches(conditions, {"Modality": "US"}) is False


def test_rule_matches_modality_array_case_insensitive():
    """Array Modality condition: comparison is case-insensitive."""
    conditions = [{"tag": "Modality", "value": ["ct", "mr"]}]
    assert _rule_matches(conditions, {"Modality": "CT"}) is True


def test_rule_matches_modality_single_element_array():
    """Single-element array behaves like a string condition."""
    conditions = [{"tag": "Modality", "value": ["CT"]}]
    assert _rule_matches(conditions, {"Modality": "CT"}) is True
    assert _rule_matches(conditions, {"Modality": "MR"}) is False


def test_rule_matches_modality_array_and_other_tag_both_match():
    """AND logic: Modality array + BodyPartExamined string — both conditions satisfied."""
    conditions = [
        {"tag": "Modality", "value": ["CT", "MR"]},
        {"tag": "BodyPartExamined", "value": "CHEST"},
    ]
    assert _rule_matches(conditions, {"Modality": "CT", "BodyPartExamined": "CHEST"}) is True
    assert _rule_matches(conditions, {"Modality": "MR", "BodyPartExamined": "CHEST"}) is True


def test_rule_matches_modality_array_and_other_tag_body_part_fails():
    """AND logic: Modality array matches but BodyPartExamined fails → no match."""
    conditions = [
        {"tag": "Modality", "value": ["CT", "MR"]},
        {"tag": "BodyPartExamined", "value": "CHEST"},
    ]
    assert _rule_matches(conditions, {"Modality": "CT", "BodyPartExamined": "ABDOMEN"}) is False


def test_rule_matches_modality_array_and_other_tag_modality_fails():
    """AND logic: Modality array fails → no match regardless of other tag."""
    conditions = [
        {"tag": "Modality", "value": ["CT", "MR"]},
        {"tag": "BodyPartExamined", "value": "CHEST"},
    ]
    assert _rule_matches(conditions, {"Modality": "US", "BodyPartExamined": "CHEST"}) is False


# ── _evaluate_routing_rules ───────────────────────────────────────────────────


def _make_db_factory_with_study_and_rules(study_row, rules):
    """Build a db_factory mock returning study_row and rules."""
    call_count = [0]

    def db_factory():
        conn = MagicMock()
        cur = MagicMock()
        cur.__enter__ = lambda s: s
        cur.__exit__ = MagicMock(return_value=False)

        call_count[0] += 1
        if call_count[0] == 1:
            cur.fetchone.return_value = study_row
        else:
            cur.fetchall.return_value = rules

        conn.cursor.return_value = cur
        conn.__enter__ = lambda s: s
        conn.__exit__ = MagicMock(return_value=False)
        return conn

    return db_factory


def test_evaluate_routing_rules_first_match_wins():
    """First matching rule by priority wins."""
    study_row = ("CT", "CHEST", None, None, None)
    rules = [
        (1, 10, None, [{"tag": "Modality", "value": "CT"}]),    # priority 5 → matches
        (2, 20, 3,    [{"tag": "Modality", "value": "CT"}]),    # priority 10 → also matches, but skipped
    ]

    db_factory = _make_db_factory_with_study_and_rules(study_row, rules)
    matched_rule_id, matched_dest_id, matched_profile_id, modality = \
        _evaluate_routing_rules("demo-org", "1.2.3", db_factory)

    assert matched_rule_id == 1
    assert matched_dest_id == 10
    assert matched_profile_id is None
    assert modality == "CT"


def test_evaluate_routing_rules_no_match():
    """Returns all None when no rule matches."""
    study_row = ("MR", None, None, None, None)
    rules = [
        (1, 10, None, [{"tag": "Modality", "value": "CT"}]),  # CT rule, won't match MR
    ]

    db_factory = _make_db_factory_with_study_and_rules(study_row, rules)
    matched_rule_id, matched_dest_id, matched_profile_id, modality = \
        _evaluate_routing_rules("demo-org", "1.2.3", db_factory)

    assert matched_rule_id is None
    assert matched_dest_id is None
    assert matched_profile_id is None
    assert modality == "MR"  # modality is still returned even with no match


def test_evaluate_routing_rules_returns_profile_id_from_rule():
    """Matched rule's profile_id is returned."""
    study_row = ("CT", None, None, None, None)
    rules = [
        (7, 5, 42, [{"tag": "Modality", "value": "CT"}]),  # profile_id=42
    ]

    db_factory = _make_db_factory_with_study_and_rules(study_row, rules)
    _, _, matched_profile_id, _ = _evaluate_routing_rules("demo-org", "1.2.3", db_factory)

    assert matched_profile_id == 42


def test_evaluate_routing_rules_db_error_returns_none():
    """DB failure returns all None gracefully (Strict fallback)."""
    def db_factory():
        conn = MagicMock()
        conn.cursor.side_effect = RuntimeError("DB connection failure")
        return conn

    matched_rule_id, matched_dest_id, matched_profile_id, modality = \
        _evaluate_routing_rules("demo-org", "1.2.3", db_factory)

    assert matched_rule_id is None
    assert matched_dest_id is None
    assert matched_profile_id is None
    assert modality is None


def test_evaluate_routing_rules_no_study_row_returns_none():
    """Returns all None when study row doesn't exist."""
    def db_factory():
        conn = MagicMock()
        cur = MagicMock()
        cur.__enter__ = lambda s: s
        cur.__exit__ = MagicMock(return_value=False)
        cur.fetchone.return_value = None
        conn.cursor.return_value = cur
        conn.__enter__ = lambda s: s
        conn.__exit__ = MagicMock(return_value=False)
        return conn

    matched_rule_id, matched_dest_id, _, modality = \
        _evaluate_routing_rules("demo-org", "1.2.3", db_factory)

    assert matched_rule_id is None
    assert modality is None


# ── _dispatch_after_anonymised ────────────────────────────────────────────────


def _make_simple_db_factory(update_result=1):
    """db_factory that succeeds on UPDATE (rowcount=update_result)."""
    def db_factory():
        conn = MagicMock()
        cur = MagicMock()
        cur.__enter__ = lambda s: s
        cur.__exit__ = MagicMock(return_value=False)
        cur.rowcount = update_result
        conn.cursor.return_value = cur
        conn.__enter__ = lambda s: s
        conn.__exit__ = MagicMock(return_value=False)
        return conn
    return db_factory


def test_dispatch_no_rule_match_calls_auto_send():
    """With no rule match (matched_rule_id=None), falls back to auto-send."""
    redis_client = MagicMock()
    db_factory = _make_simple_db_factory()

    with patch("anon_engine.main._maybe_enqueue_deliver") as mock_auto_send:
        _dispatch_after_anonymised(
            org_id="demo-org",
            study_uid="1.2.3",
            alias_id="alias-uuid",
            matched_rule_id=None,
            matched_destination_id=None,
            modality="CT",
            redis_client=redis_client,
            db_factory=db_factory,
        )

    mock_auto_send.assert_called_once_with(
        "demo-org", "1.2.3", "alias-uuid", redis_client, db_factory
    )
    # No forward_jobs should be enqueued
    redis_client.rpush.assert_not_called()


def test_dispatch_rule_match_non_phi_modality_enqueues_forward_job():
    """Non-PHI modality with matched rule enqueues forward_jobs and sets forwarding."""
    redis_client = MagicMock()
    db_factory = _make_simple_db_factory()

    _dispatch_after_anonymised(
        org_id="demo-org",
        study_uid="1.2.3",
        alias_id="alias-uuid",
        matched_rule_id=7,
        matched_destination_id=3,
        modality="CT",  # not in PHI_FLAGGED_MODALITIES
        redis_client=redis_client,
        db_factory=db_factory,
    )

    redis_client.rpush.assert_called_once()
    call_args = redis_client.rpush.call_args
    queue_name = call_args[0][0]
    payload = json.loads(call_args[0][1])

    from shared.queue_names import FORWARD_JOBS
    assert queue_name == FORWARD_JOBS
    assert payload["org_id"] == "demo-org"
    assert payload["alias_id"] == "alias-uuid"
    assert payload["destination_id"] == 3
    # study_instance_uid must NOT be in the payload (PHI safety)
    assert "study_instance_uid" not in payload
    assert "study_uid" not in payload


@pytest.mark.parametrize("phi_modality", sorted(_PHI_FLAGGED_MODALITIES))
def test_dispatch_rule_match_phi_flagged_modality_sets_pending_review(phi_modality):
    """PHI-flagged modalities (US, SC, NM) set status pending_review instead of forwarding.

    Key invariant: forward_jobs is NOT enqueued. The DB update is verified via
    the conn mock created inside the factory.
    """
    redis_client = MagicMock()
    conns: list = []

    def db_factory():
        conn = MagicMock()
        cur = MagicMock()
        cur.__enter__ = lambda s: s
        cur.__exit__ = MagicMock(return_value=False)
        cur.rowcount = 1
        conn.cursor.return_value = cur
        conn.__enter__ = lambda s: s
        conn.__exit__ = MagicMock(return_value=False)
        conns.append(conn)
        return conn

    _dispatch_after_anonymised(
        org_id="demo-org",
        study_uid="1.2.3",
        alias_id="alias-uuid",
        matched_rule_id=7,
        matched_destination_id=3,
        modality=phi_modality,
        redis_client=redis_client,
        db_factory=db_factory,
    )

    # forward_jobs must NOT be enqueued — study is held for review
    redis_client.rpush.assert_not_called()

    # A DB connection must have been acquired for the status update
    assert len(conns) >= 1
    last_conn = conns[-1]
    last_conn.cursor.assert_called()


def test_dispatch_rule_match_none_destination_falls_back_to_auto_send():
    """If matched_destination_id is None (orphaned rule), falls back to auto-send."""
    redis_client = MagicMock()
    db_factory = _make_simple_db_factory()

    with patch("anon_engine.main._maybe_enqueue_deliver") as mock_auto_send:
        _dispatch_after_anonymised(
            org_id="demo-org",
            study_uid="1.2.3",
            alias_id="alias-uuid",
            matched_rule_id=7,
            matched_destination_id=None,  # destination was deleted
            modality="CT",
            redis_client=redis_client,
            db_factory=db_factory,
        )

    mock_auto_send.assert_called_once()
    redis_client.rpush.assert_not_called()
