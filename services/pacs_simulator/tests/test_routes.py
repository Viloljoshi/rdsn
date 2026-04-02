"""Tests for app.main Flask routes — proxy behaviour and send endpoint.

Gateway calls are mocked via unittest.mock. The Flask test client is used
for all HTTP assertions.
"""

import io
from unittest.mock import MagicMock, patch

import pytest

# Ensure ADMIN_PASSWORD is set before importing app.main which imports config.
import os
os.environ.setdefault("ADMIN_PASSWORD", "test-password")


@pytest.fixture()
def app():
    from app.main import create_app
    application = create_app()
    application.config["TESTING"] = True
    return application


@pytest.fixture()
def client(app):
    return app.test_client()


# ── /api/send ─────────────────────────────────────────────────────────────────

def test_send_with_valid_file_returns_queued_count(client):
    """POST /api/send with one file returns {"queued": 1}."""
    with patch("app.main.queue.add_study_file", return_value="some-id") as mock_add:
        resp = client.post(
            "/api/send",
            data={"file": (io.BytesIO(b"\x00" * 16), "study.dcm")},
            content_type="multipart/form-data",
        )
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["queued"] == 1
    mock_add.assert_called_once_with("study.dcm", b"\x00" * 16)


def test_send_without_file_returns_400(client):
    """POST /api/send with no file returns 400."""
    resp = client.post("/api/send", data={}, content_type="multipart/form-data")
    assert resp.status_code == 400
    assert "error" in resp.get_json()


def test_send_multiple_files_queues_all(client):
    """POST /api/send with multiple files queues each one."""
    with patch("app.main.queue.add_study_file", return_value="id") as mock_add:
        resp = client.post(
            "/api/send",
            data={
                "file": [
                    (io.BytesIO(b"a"), "a.dcm"),
                    (io.BytesIO(b"b"), "b.dcm"),
                ]
            },
            content_type="multipart/form-data",
        )
    assert resp.status_code == 200
    assert resp.get_json()["queued"] == 2
    assert mock_add.call_count == 2


# ── /api/queue ────────────────────────────────────────────────────────────────

def test_queue_returns_status_list(client):
    """GET /api/queue returns the list from queue.get_status()."""
    fake_items = [{"id": "1", "filename": "a.dcm", "status": "done", "error": None}]
    with patch("app.main.queue.get_status", return_value=fake_items):
        resp = client.get("/api/queue")
    assert resp.status_code == 200
    assert resp.get_json() == fake_items


# ── /api/studies ──────────────────────────────────────────────────────────────

def test_list_studies_proxies_gateway(client):
    """GET /api/studies proxies to gateway and returns JSON."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.ok = True
    mock_resp.json.return_value = {"studies": [], "page": 1, "limit": 20}

    with patch("app.main.auth.get_token", return_value="tok"), \
         patch("app.main.requests.get", return_value=mock_resp) as mock_get:
        resp = client.get("/api/studies")

    assert resp.status_code == 200
    assert "studies" in resp.get_json()
    call_url = mock_get.call_args[0][0]
    assert call_url.endswith("/studies")


def test_list_studies_retries_on_401(client):
    """GET /api/studies retries once after 401, succeeding on second attempt."""
    resp_401 = MagicMock(status_code=401, ok=False)
    resp_ok = MagicMock(status_code=200, ok=True)
    resp_ok.json.return_value = {"studies": []}

    with patch("app.main.auth.get_token", return_value="tok"), \
         patch("app.main.auth.reauthenticate", return_value="new-tok"), \
         patch("app.main.requests.get", side_effect=[resp_401, resp_ok]):
        resp = client.get("/api/studies")

    assert resp.status_code == 200


def test_list_studies_returns_502_on_gateway_unreachable(client):
    """GET /api/studies returns 502 when gateway raises a connection error."""
    import requests as req_lib

    with patch("app.main.auth.get_token", return_value="tok"), \
         patch("app.main.requests.get", side_effect=req_lib.ConnectionError("refused")):
        resp = client.get("/api/studies")

    assert resp.status_code == 502
    assert "error" in resp.get_json()


# ── /api/studies/<id>/restore ─────────────────────────────────────────────────

def test_send_back_downloads_and_reuploads(client):
    """POST /api/studies/<id>/restore downloads anon bytes and POSTs to gateway restore."""
    dicom_bytes = b"\xde\xad\xbe\xef"

    dl_resp = MagicMock(status_code=200, ok=True)
    dl_resp.content = dicom_bytes
    dl_resp.headers = {"Content-Type": "application/octet-stream", "Content-Disposition": "attachment"}

    restore_resp = MagicMock(status_code=202, ok=True)
    restore_resp.json.return_value = {"status": "restoring"}

    alias = "abc123"

    def fake_get(url, **kwargs):
        assert f"/studies/{alias}/anonymised" in url
        return dl_resp

    def fake_post(url, **kwargs):
        assert f"/studies/{alias}/restore" in url
        files = kwargs.get("files", {})
        assert "file" in files
        return restore_resp

    with patch("app.main.auth.get_token", return_value="tok"), \
         patch("app.main.requests.get", side_effect=fake_get), \
         patch("app.main.requests.post", side_effect=fake_post):
        resp = client.post(f"/api/studies/{alias}/restore")

    assert resp.status_code == 202
    assert resp.get_json()["status"] == "restoring"
