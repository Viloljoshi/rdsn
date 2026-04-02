"""Tests for shared.event_publisher.publish_study_status."""

import json
from unittest.mock import MagicMock, patch

import pytest

from shared.event_publisher import publish_study_status
from shared.queue_names import STUDY_STATUS_CHANGED


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_redis() -> MagicMock:
    """Return a mock that behaves like a connected Redis client."""
    return MagicMock()


# ---------------------------------------------------------------------------
# Test scenarios
# ---------------------------------------------------------------------------


def test_happy_path_calls_publish_with_correct_args():
    """Scenario 1: all fields present — publish is called with the right channel and payload."""
    mock_redis = _make_redis()

    publish_study_status(
        mock_redis,
        study_instance_uid="1.2.3",
        alias_id="uuid",
        org_id="org",
        status="anonymised",
    )

    mock_redis.publish.assert_called_once()
    channel, payload_str = mock_redis.publish.call_args.args
    assert channel == STUDY_STATUS_CHANGED

    payload = json.loads(payload_str)
    assert payload["study_instance_uid"] == "1.2.3"
    assert payload["alias_id"] == "uuid"
    assert payload["org_id"] == "org"
    assert payload["status"] == "anonymised"


def test_null_alias_id_serialises_as_null():
    """Scenario 2: alias_id=None must appear as JSON null, no exception raised."""
    mock_redis = _make_redis()

    publish_study_status(
        mock_redis,
        study_instance_uid="1.2.3",
        alias_id=None,
        org_id="org",
        status="received",
    )

    _, payload_str = mock_redis.publish.call_args.args
    payload = json.loads(payload_str)
    assert payload["alias_id"] is None


def test_null_study_instance_uid_serialises_as_null():
    """Scenario 3: study_instance_uid=None must appear as JSON null, no exception raised."""
    mock_redis = _make_redis()

    publish_study_status(
        mock_redis,
        study_instance_uid=None,
        alias_id="uuid",
        org_id="org",
        status="receiving",
    )

    _, payload_str = mock_redis.publish.call_args.args
    payload = json.loads(payload_str)
    assert payload["study_instance_uid"] is None


def test_redis_exception_does_not_propagate():
    """Scenario 4: if redis.publish raises, the function swallows the error."""
    mock_redis = _make_redis()
    mock_redis.publish.side_effect = Exception("conn error")

    # Must not raise
    publish_study_status(
        mock_redis,
        study_instance_uid="1.2.3",
        alias_id="uuid",
        org_id="org",
        status="anonymised",
    )


def test_redis_exception_is_logged():
    """Scenario 4 (extended): the exception must be logged at ERROR level."""
    mock_redis = _make_redis()
    mock_redis.publish.side_effect = Exception("conn error")

    with patch("shared.event_publisher.logger") as mock_logger:
        publish_study_status(
            mock_redis,
            study_instance_uid="1.2.3",
            alias_id="uuid",
            org_id="org",
            status="anonymised",
        )
        mock_logger.error.assert_called_once()


def test_payload_round_trip():
    """Scenario 5: JSON deserialised from the published string equals the original dict."""
    mock_redis = _make_redis()
    expected = {
        "study_instance_uid": "1.2.3",
        "alias_id": "uuid",
        "org_id": "org",
        "status": "anonymised",
    }

    publish_study_status(mock_redis, **expected)

    _, payload_str = mock_redis.publish.call_args.args
    assert json.loads(payload_str) == expected
