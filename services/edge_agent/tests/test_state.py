"""Tests for edge_agent.state — durable, resumable, idempotent job state."""

import pytest

from edge_agent.state import EdgeState, EdgeStatus


@pytest.fixture
def state(tmp_path):
    return EdgeState(str(tmp_path / "state.db"))


def test_register_allocates_aliases_once(state):
    first = state.register_study("sk-1", "demo-org", modality="MR")
    assert first["created"] is True
    assert first["status"] == EdgeStatus.PENDING
    assert first["alias_id"] and first["alias_study_uid"]
    assert first["modality"] == "MR"

    # Re-register (resume / re-ingest) → SAME alias ids, not regenerated.
    again = state.register_study("sk-1", "demo-org", modality="MR")
    assert again["created"] is False
    assert again["alias_id"] == first["alias_id"]
    assert again["alias_study_uid"] == first["alias_study_uid"]


def test_distinct_studies_get_distinct_aliases(state):
    a = state.register_study("sk-1", "demo-org")
    b = state.register_study("sk-2", "demo-org")
    assert a["alias_id"] != b["alias_id"]
    assert a["alias_study_uid"] != b["alias_study_uid"]


def test_cas_transition_only_one_winner(state):
    state.register_study("sk-1", "demo-org")
    # First claim from pending → anonymising wins.
    assert state.transition("sk-1", EdgeStatus.PENDING, EdgeStatus.ANONYMISING) is True
    # A second claim from pending loses (status already moved).
    assert state.transition("sk-1", EdgeStatus.PENDING, EdgeStatus.ANONYMISING) is False


def test_file_progress(state):
    state.register_study("sk-1", "demo-org")
    state.set_file_count("sk-1", 3)
    state.inc_files_anonymised("sk-1")
    state.inc_files_anonymised("sk-1")
    row = state.get("sk-1")
    assert row["file_count"] == 3
    assert row["files_anonymised"] == 2


def test_failed_is_terminal_and_not_recovered(state):
    state.register_study("sk-1", "demo-org")
    state.mark_failed("sk-1", "boom")
    assert state.get("sk-1")["status"] == EdgeStatus.FAILED
    state.recover_orphans()
    assert state.get("sk-1")["status"] == EdgeStatus.FAILED  # still failed


def test_recover_orphans_resets_in_progress(state):
    # anonymising → pending, forwarding → anonymised, result_pending → forwarded
    state.register_study("a", "demo-org")
    state.transition("a", EdgeStatus.PENDING, EdgeStatus.ANONYMISING)
    state.register_study("b", "demo-org")
    state.transition("b", EdgeStatus.PENDING, EdgeStatus.ANONYMISING)
    state.transition("b", EdgeStatus.ANONYMISING, EdgeStatus.ANONYMISED)
    state.transition("b", EdgeStatus.ANONYMISED, EdgeStatus.FORWARDING)

    recovered = state.recover_orphans()
    assert recovered == 2
    assert state.get("a")["status"] == EdgeStatus.PENDING
    assert state.get("b")["status"] == EdgeStatus.ANONYMISED


def test_delivered_not_recovered(state):
    state.register_study("a", "demo-org")
    # walk to delivered
    for frm, to in [
        (EdgeStatus.PENDING, EdgeStatus.ANONYMISING),
        (EdgeStatus.ANONYMISING, EdgeStatus.ANONYMISED),
        (EdgeStatus.ANONYMISED, EdgeStatus.FORWARDING),
        (EdgeStatus.FORWARDING, EdgeStatus.FORWARDED),
        (EdgeStatus.FORWARDED, EdgeStatus.RESULT_PENDING),
        (EdgeStatus.RESULT_PENDING, EdgeStatus.DELIVERED),
    ]:
        assert state.transition("a", frm, to) is True
    state.recover_orphans()
    assert state.get("a")["status"] == EdgeStatus.DELIVERED


def test_list_by_status(state):
    state.register_study("a", "demo-org")
    state.register_study("b", "demo-org")
    state.transition("b", EdgeStatus.PENDING, EdgeStatus.ANONYMISING)
    pending = state.list_by_status(EdgeStatus.PENDING)
    assert [r["study_key"] for r in pending] == ["a"]
