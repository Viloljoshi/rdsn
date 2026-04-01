"""Tests for app.auth — auto-login and silent re-auth."""

import importlib
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def reset_auth_module():
    """Reset auth module global state between tests."""
    import app.auth as auth_mod
    original = auth_mod._token
    yield
    auth_mod._token = original


def test_get_token_calls_authenticate_on_cold_start(monkeypatch):
    """get_token() triggers _authenticate() when no token is cached."""
    import app.auth as auth_mod
    auth_mod._token = None

    with patch.object(auth_mod, "_authenticate", return_value="tok-abc") as mock_auth:
        token = auth_mod.get_token()

    assert token == "tok-abc"
    mock_auth.assert_called_once()


def test_get_token_returns_cached_token(monkeypatch):
    """get_token() does NOT call _authenticate() when token is already set."""
    import app.auth as auth_mod
    auth_mod._token = "cached-token"

    with patch.object(auth_mod, "_authenticate") as mock_auth:
        token = auth_mod.get_token()

    assert token == "cached-token"
    mock_auth.assert_not_called()


def test_reauthenticate_clears_and_refetches():
    """reauthenticate() clears the cached token then fetches a new one."""
    import app.auth as auth_mod
    auth_mod._token = "old-token"

    with patch.object(auth_mod, "_authenticate", return_value="new-token") as mock_auth:
        result = auth_mod.reauthenticate()

    assert result == "new-token"
    assert auth_mod._token == "new-token"
    mock_auth.assert_called_once()


def test_authenticate_raises_on_401():
    """_authenticate() raises RuntimeError when gateway returns 401."""
    import app.auth as auth_mod

    mock_resp = MagicMock()
    mock_resp.status_code = 401
    mock_resp.ok = False

    with patch("app.auth.requests.post", return_value=mock_resp):
        with pytest.raises(RuntimeError, match="rejected admin credentials"):
            auth_mod._authenticate()


def test_authenticate_raises_on_connection_error():
    """_authenticate() raises RuntimeError when gateway is unreachable."""
    import app.auth as auth_mod
    import requests as req_lib

    with patch("app.auth.requests.post", side_effect=req_lib.ConnectionError("refused")):
        with pytest.raises(RuntimeError, match="Cannot reach gateway"):
            auth_mod._authenticate()


def test_authenticate_raises_when_no_access_token_in_response():
    """_authenticate() raises RuntimeError if response JSON lacks access_token."""
    import app.auth as auth_mod

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.ok = True
    mock_resp.json.return_value = {"token_type": "bearer"}  # missing access_token

    with patch("app.auth.requests.post", return_value=mock_resp):
        with pytest.raises(RuntimeError, match="No access_token"):
            auth_mod._authenticate()


def test_authenticate_success_returns_token():
    """_authenticate() returns the access_token string on success."""
    import app.auth as auth_mod

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.ok = True
    mock_resp.json.return_value = {"access_token": "jwt-xyz", "token_type": "bearer"}

    with patch("app.auth.requests.post", return_value=mock_resp):
        token = auth_mod._authenticate()

    assert token == "jwt-xyz"
