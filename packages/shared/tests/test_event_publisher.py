"""Tests for shared.event_publisher.publish_study_status."""

import json
from unittest.mock import MagicMock, patch

import pytest

from shared.event_publisher import publish_study_status


# ---------------------------------------------------------------------------
# Test scenarios
# ---------------------------------------------------------------------------


def test_happy_path_posts_to_configured_url(monkeypatch):
    """Scenario 1: PACS_WEBHOOK_URL set — urlopen called with correct URL and JSON body."""
    monkeypatch.setenv("PACS_WEBHOOK_URL", "http://pacs-simulator:3002/api/webhook")

    with patch("shared.event_publisher.urllib.request.urlopen") as mock_open, \
         patch("shared.event_publisher.urllib.request.Request") as mock_req_cls:
        mock_req_cls.return_value = MagicMock()
        publish_study_status(
            study_instance_uid="1.2.3",
            alias_id="uuid",
            org_id="org",
            status="anonymised",
        )

    mock_req_cls.assert_called_once()
    args, kwargs = mock_req_cls.call_args
    assert args[0] == "http://pacs-simulator:3002/api/webhook"
    body = json.loads(kwargs["data"])
    assert body["type"] == "study_status"
    assert body["study_instance_uid"] == "1.2.3"
    assert body["alias_id"] == "uuid"
    assert body["org_id"] == "org"
    assert body["status"] == "anonymised"
    assert kwargs["headers"]["Content-Type"] == "application/json"
    mock_open.assert_called_once()


def test_no_url_is_noop(monkeypatch):
    """Scenario 2: PACS_WEBHOOK_URL unset — urlopen is never called."""
    monkeypatch.delenv("PACS_WEBHOOK_URL", raising=False)

    with patch("shared.event_publisher.urllib.request.urlopen") as mock_open:
        publish_study_status(
            study_instance_uid="1.2.3",
            alias_id="uuid",
            org_id="org",
            status="anonymised",
        )

    mock_open.assert_not_called()


def test_empty_url_is_noop(monkeypatch):
    """Scenario 2b: PACS_WEBHOOK_URL set to empty string — urlopen is never called."""
    monkeypatch.setenv("PACS_WEBHOOK_URL", "")

    with patch("shared.event_publisher.urllib.request.urlopen") as mock_open:
        publish_study_status(
            study_instance_uid="1.2.3",
            alias_id="uuid",
            org_id="org",
            status="anonymised",
        )

    mock_open.assert_not_called()


def test_null_alias_id_serialises_as_null(monkeypatch):
    """Scenario 3: alias_id=None must appear as JSON null, no exception raised."""
    monkeypatch.setenv("PACS_WEBHOOK_URL", "http://pacs-simulator:3002/api/webhook")

    with patch("shared.event_publisher.urllib.request.urlopen"), \
         patch("shared.event_publisher.urllib.request.Request") as mock_req_cls:
        mock_req_cls.return_value = MagicMock()
        publish_study_status(
            study_instance_uid="1.2.3",
            alias_id=None,
            org_id="org",
            status="received",
        )

    body = json.loads(mock_req_cls.call_args.kwargs["data"])
    assert body["alias_id"] is None


def test_null_study_instance_uid_serialises_as_null(monkeypatch):
    """Scenario 3b: study_instance_uid=None must appear as JSON null, no exception raised."""
    monkeypatch.setenv("PACS_WEBHOOK_URL", "http://pacs-simulator:3002/api/webhook")

    with patch("shared.event_publisher.urllib.request.urlopen"), \
         patch("shared.event_publisher.urllib.request.Request") as mock_req_cls:
        mock_req_cls.return_value = MagicMock()
        publish_study_status(
            study_instance_uid=None,
            alias_id="uuid",
            org_id="org",
            status="receiving",
        )

    body = json.loads(mock_req_cls.call_args.kwargs["data"])
    assert body["study_instance_uid"] is None


def test_urlopen_exception_does_not_propagate(monkeypatch):
    """Scenario 4: if urlopen raises, the function swallows the error."""
    monkeypatch.setenv("PACS_WEBHOOK_URL", "http://pacs-simulator:3002/api/webhook")

    with patch("shared.event_publisher.urllib.request.urlopen", side_effect=Exception("refused")), \
         patch("shared.event_publisher.urllib.request.Request", return_value=MagicMock()):
        # Must not raise
        publish_study_status(
            study_instance_uid="1.2.3",
            alias_id="uuid",
            org_id="org",
            status="anonymised",
        )


def test_urlopen_exception_is_logged(monkeypatch):
    """Scenario 4 (extended): the exception must be logged at ERROR level with exc_info."""
    monkeypatch.setenv("PACS_WEBHOOK_URL", "http://pacs-simulator:3002/api/webhook")

    with patch("shared.event_publisher.urllib.request.urlopen", side_effect=Exception("refused")), \
         patch("shared.event_publisher.urllib.request.Request", return_value=MagicMock()), \
         patch("shared.event_publisher.logger") as mock_logger:
        publish_study_status(
            study_instance_uid="1.2.3",
            alias_id="uuid",
            org_id="org",
            status="anonymised",
        )
        mock_logger.error.assert_called_once()
        _, kwargs = mock_logger.error.call_args
        assert kwargs.get("exc_info") is True


def test_payload_includes_type_field(monkeypatch):
    """Scenario 5: payload always contains type='study_status' for SSE routing."""
    monkeypatch.setenv("PACS_WEBHOOK_URL", "http://pacs-simulator:3002/api/webhook")

    with patch("shared.event_publisher.urllib.request.urlopen"), \
         patch("shared.event_publisher.urllib.request.Request") as mock_req_cls:
        mock_req_cls.return_value = MagicMock()
        publish_study_status(
            study_instance_uid="1.2.3",
            alias_id="uuid",
            org_id="org",
            status="delivered",
        )

    body = json.loads(mock_req_cls.call_args.kwargs["data"])
    assert body["type"] == "study_status"


def test_webhook_url_param_overrides_env_var(monkeypatch):
    """Scenario 6: explicit webhook_url param takes precedence over PACS_WEBHOOK_URL env var."""
    monkeypatch.setenv("PACS_WEBHOOK_URL", "http://old-url:3002/api/webhook")
    override_url = "http://new-url:3002/api/webhook"

    with patch("shared.event_publisher.urllib.request.urlopen"), \
         patch("shared.event_publisher.urllib.request.Request") as mock_req_cls:
        mock_req_cls.return_value = MagicMock()
        publish_study_status(
            study_instance_uid="1.2.3",
            alias_id="uuid",
            org_id="org",
            status="anonymised",
            webhook_url=override_url,
        )

    args, _ = mock_req_cls.call_args
    assert args[0] == override_url


def test_webhook_url_param_empty_falls_back_to_env_var(monkeypatch):
    """Scenario 6b: webhook_url=None falls back to PACS_WEBHOOK_URL env var."""
    monkeypatch.setenv("PACS_WEBHOOK_URL", "http://pacs-simulator:3002/api/webhook")

    with patch("shared.event_publisher.urllib.request.urlopen") as mock_open, \
         patch("shared.event_publisher.urllib.request.Request") as mock_req_cls:
        mock_req_cls.return_value = MagicMock()
        publish_study_status(
            study_instance_uid="1.2.3",
            alias_id="uuid",
            org_id="org",
            status="anonymised",
            webhook_url=None,
        )

    mock_open.assert_called_once()


def test_positional_arg_raises_type_error():
    """Signature guard: publish_study_status accepts no positional arguments."""
    with pytest.raises(TypeError):
        publish_study_status("unexpected_positional")  # type: ignore[call-arg]
