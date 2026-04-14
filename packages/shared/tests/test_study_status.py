"""Tests for the StudyStatus enum."""

import json

from shared.study_status import StudyStatus

# ── Existing values ───────────────────────────────────────────────────────────


def test_existing_values_are_strings():
    assert StudyStatus.receiving == "receiving"
    assert StudyStatus.received == "received"
    assert StudyStatus.anonymising == "anonymising"
    assert StudyStatus.anonymised == "anonymised"
    assert StudyStatus.delivered == "delivered"
    assert StudyStatus.restoring == "restoring"
    assert StudyStatus.restored == "restored"


def test_serialises_to_json_without_value():
    """str enum must serialise without .value so FastAPI responses work."""
    result = json.dumps(StudyStatus.received)
    assert result == '"received"'


def test_receiving_constructs_from_string():
    assert StudyStatus("receiving") == StudyStatus.receiving


def test_can_construct_from_string():
    assert StudyStatus("anonymised") == StudyStatus.anonymised


# ── New AI routing values ─────────────────────────────────────────────────────


def test_new_ai_routing_values_are_strings():
    assert StudyStatus.pending_review == "pending_review"
    assert StudyStatus.blocked == "blocked"
    assert StudyStatus.forwarding == "forwarding"
    assert StudyStatus.forwarded == "forwarded"
    assert StudyStatus.results_received == "results_received"
    assert StudyStatus.reidentifying == "reidentifying"
    assert StudyStatus.ai_completed == "ai_completed"
    assert StudyStatus.forwarding_failed == "forwarding_failed"


def test_all_nineteen_values_defined():
    assert len(StudyStatus) == 19


def test_ai_routing_values_construct_from_string():
    assert StudyStatus("pending_review") == StudyStatus.pending_review
    assert StudyStatus("forwarding_failed") == StudyStatus.forwarding_failed
    assert StudyStatus("ai_completed") == StudyStatus.ai_completed


# ── Terminal state tests ──────────────────────────────────────────────────────


def test_terminal_states():
    """restored, ai_completed, blocked, forwarding_failed are terminal."""
    assert StudyStatus.restored.is_terminal
    assert StudyStatus.ai_completed.is_terminal
    assert StudyStatus.blocked.is_terminal
    assert StudyStatus.forwarding_failed.is_terminal


def test_non_terminal_states():
    non_terminal = [
        StudyStatus.receiving,
        StudyStatus.received,
        StudyStatus.anonymising,
        StudyStatus.anonymised,
        StudyStatus.delivered,
        StudyStatus.restoring,
        StudyStatus.pending_review,
        StudyStatus.forwarding,
        StudyStatus.forwarded,
        StudyStatus.results_received,
        StudyStatus.reidentifying,
    ]
    for status in non_terminal:
        assert not status.is_terminal, f"{status} should not be terminal"


def test_exactly_six_terminal_states():
    terminal = [s for s in StudyStatus if s.is_terminal]
    assert set(terminal) == {
        StudyStatus.restored,
        StudyStatus.ai_completed,
        StudyStatus.blocked,
        StudyStatus.forwarding_failed,
        StudyStatus.ai_result_delivered,
        StudyStatus.ai_result_failed,
    }


# ── Queue name uniqueness ─────────────────────────────────────────────────────


def test_queue_names_are_non_overlapping():
    """All queue name constants must be distinct strings."""
    from shared import queue_names

    all_queues = [
        queue_names.ANON_JOBS,
        queue_names.ANON_JOBS_PROCESSING,
        queue_names.RESTORE_JOBS,
        queue_names.RESTORE_JOBS_PROCESSING,
        queue_names.DELIVER_JOBS,
        queue_names.DELIVER_JOBS_PROCESSING,
        queue_names.FORWARD_JOBS,
        queue_names.FORWARD_JOBS_PROCESSING,
        queue_names.REIDENTIFY_JOBS,
        queue_names.REIDENTIFY_JOBS_PROCESSING,
    ]
    assert len(all_queues) == len(set(all_queues)), "Duplicate queue name constant detected"
