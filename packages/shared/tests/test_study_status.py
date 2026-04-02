"""Tests for the StudyStatus enum."""

import json

from shared.study_status import StudyStatus


def test_values_are_strings():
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


def test_only_restored_is_terminal():
    terminal = [s for s in StudyStatus if s.is_terminal]
    assert terminal == [StudyStatus.restored]


def test_non_terminal_states():
    non_terminal = [
        StudyStatus.receiving,
        StudyStatus.received,
        StudyStatus.anonymising,
        StudyStatus.anonymised,
        StudyStatus.delivered,
        StudyStatus.restoring,
    ]
    for status in non_terminal:
        assert not status.is_terminal, f"{status} should not be terminal"


def test_all_seven_values_defined():
    assert len(StudyStatus) == 7


def test_receiving_constructs_from_string():
    assert StudyStatus("receiving") == StudyStatus.receiving


def test_can_construct_from_string():
    assert StudyStatus("anonymised") == StudyStatus.anonymised
