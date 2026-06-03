"""Tests for app.main Flask routes — proxy behaviour and send endpoint.

Gateway calls are mocked via unittest.mock. The Flask test client is used
for all HTTP assertions.
"""

import io
import zipfile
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


# ── /api/studies/<id>/anonymised passthrough ─────────────────────────────────

def test_download_anonymised_proxies_gateway(client):
    """GET /api/studies/<id>/anonymised passes the gateway response through."""
    dl_resp = MagicMock(status_code=200, ok=True)
    dl_resp.content = b"PKZIPBODY"
    dl_resp.headers = {"Content-Type": "application/zip",
                       "Content-Disposition": 'attachment; filename="x.zip"'}

    with patch("app.main.auth.get_token", return_value="tok"), \
         patch("app.main.requests.get", return_value=dl_resp):
        resp = client.get("/api/studies/alias-1/anonymised")

    assert resp.status_code == 200
    assert resp.data == b"PKZIPBODY"
    assert resp.headers.get("Content-Type") == "application/zip"


# ── /api/send — ZIP extraction ───────────────────────────────────────────────

def _make_zip(entries: dict[str, bytes]) -> bytes:
    """Build an in-memory ZIP archive from a {name: data} dict."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_send_zip_calls_batch_with_all_entries(client):
    """Upload a ZIP → add_study_files_batch called with all non-metadata entries."""
    zip_bytes = _make_zip({
        "scan1.dcm": b"dicom1",
        "scan2.ima": b"dicom2",
        "no_ext_file": b"dicom3",
    })

    with patch("app.main.queue.add_study_files_batch", return_value=3) as mock_batch:
        resp = client.post(
            "/api/send",
            data={"file": (io.BytesIO(zip_bytes), "study.zip")},
            content_type="multipart/form-data",
        )

    assert resp.status_code == 200
    assert resp.get_json()["queued"] == 3
    mock_batch.assert_called_once()
    batch_arg = mock_batch.call_args[0][0]
    names = {name for name, _ in batch_arg}
    assert names == {"scan1.dcm", "scan2.ima", "no_ext_file"}


def test_send_zip_skips_macosx_and_dot_underscore(client):
    """ZIP entries under __MACOSX/ and ._ prefixed files are excluded."""
    zip_bytes = _make_zip({
        "real.dcm": b"dicom",
        "__MACOSX/._real.dcm": b"metadata",
        "._hidden": b"metadata2",
    })

    with patch("app.main.queue.add_study_files_batch", return_value=1) as mock_batch:
        resp = client.post(
            "/api/send",
            data={"file": (io.BytesIO(zip_bytes), "study.zip")},
            content_type="multipart/form-data",
        )

    assert resp.status_code == 200
    assert resp.get_json()["queued"] == 1
    batch_arg = mock_batch.call_args[0][0]
    assert len(batch_arg) == 1
    assert batch_arg[0][0] == "real.dcm"


def test_send_zip_skips_directories(client):
    """ZIP directory entries are excluded from the batch."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.mkdir("subdir")
        zf.writestr("subdir/file.dcm", b"dicom")
    zip_bytes = buf.getvalue()

    with patch("app.main.queue.add_study_files_batch", return_value=1) as mock_batch:
        resp = client.post(
            "/api/send",
            data={"file": (io.BytesIO(zip_bytes), "study.zip")},
            content_type="multipart/form-data",
        )

    assert resp.status_code == 200
    batch_arg = mock_batch.call_args[0][0]
    names = [name for name, _ in batch_arg]
    assert "subdir/" not in names
    assert "file.dcm" in names


def test_send_corrupt_zip_falls_through_to_single_file(client):
    """A corrupt ZIP falls through to add_study_file (not batch)."""
    corrupt = b"PK\x03\x04" + b"\x00" * 50  # ZIP magic but corrupt

    with patch("app.main.queue.add_study_file", return_value="id") as mock_single, \
         patch("app.main.queue.add_study_files_batch") as mock_batch:
        resp = client.post(
            "/api/send",
            data={"file": (io.BytesIO(corrupt), "bad.zip")},
            content_type="multipart/form-data",
        )

    assert resp.status_code == 200
    assert resp.get_json()["queued"] == 1
    mock_single.assert_called_once()
    mock_batch.assert_not_called()


def test_send_non_zip_uses_add_study_file(client):
    """A regular (non-ZIP) file uses add_study_file, not the batch function."""
    with patch("app.main.queue.add_study_file", return_value="id") as mock_single, \
         patch("app.main.queue.add_study_files_batch") as mock_batch:
        resp = client.post(
            "/api/send",
            data={"file": (io.BytesIO(b"\x00" * 16), "scan.dcm")},
            content_type="multipart/form-data",
        )

    assert resp.status_code == 200
    mock_single.assert_called_once()
    mock_batch.assert_not_called()


def test_send_zip_detected_by_magic_bytes(client):
    """A ZIP without .zip extension is detected via PK magic bytes."""
    zip_bytes = _make_zip({"file.dcm": b"dicom"})

    with patch("app.main.queue.add_study_files_batch", return_value=1) as mock_batch:
        resp = client.post(
            "/api/send",
            data={"file": (io.BytesIO(zip_bytes), "study.dat")},
            content_type="multipart/form-data",
        )

    assert resp.status_code == 200
    assert resp.get_json()["queued"] == 1
    mock_batch.assert_called_once()


# ── /api/worklist/reset ─────────────────────────────────────────────────────


def _make_gw_response(status_code: int = 200, json_body: dict | None = None) -> MagicMock:
    """Build a mock requests.Response for gateway calls."""
    r = MagicMock()
    r.status_code = status_code
    r.ok = (200 <= status_code < 300)
    r.json.return_value = json_body or {}
    r.text = ""
    return r


def test_reset_returns_platform_reset_true_on_gateway_success(client):
    """Gateway returns 200 → platform_reset:true in response."""
    gw_resp = _make_gw_response(200, {"reset": {"redis": "ok", "db": "ok", "minio": "ok"}})
    with patch("app.main.requests.post", return_value=gw_resp), \
         patch("app.main.auth.get_token", return_value="tok"):
        resp = client.post("/api/worklist/reset")

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert data["platform_reset"] is True
    assert data["stores"] == {"redis": "ok", "db": "ok", "minio": "ok"}


def test_reset_returns_platform_reset_false_when_demo_mode_disabled(client):
    """Gateway returns 404 → platform_reset:false, reason:demo_mode_disabled."""
    gw_resp = _make_gw_response(404)
    with patch("app.main.requests.post", return_value=gw_resp), \
         patch("app.main.auth.get_token", return_value="tok"):
        resp = client.post("/api/worklist/reset")

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert data["platform_reset"] is False
    assert data["reason"] == "demo_mode_disabled"


def test_reset_returns_platform_reset_false_when_gateway_unreachable(client):
    """requests.RequestException → platform_reset:false, local state still cleared."""
    import requests as _req_mod
    with patch("app.main.requests.post", side_effect=_req_mod.RequestException("timeout")), \
         patch("app.main.auth.get_token", return_value="tok"):
        resp = client.post("/api/worklist/reset")

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["platform_reset"] is False
    assert "Gateway unreachable" in data["reason"]


def test_reset_reauthenticates_on_401(client):
    """First 401 from gateway triggers reauthenticate, second attempt succeeds."""
    gw_401 = _make_gw_response(401)
    gw_200 = _make_gw_response(200, {"reset": {"redis": "ok", "db": "ok", "minio": "ok"}})

    with patch("app.main.requests.post", side_effect=[gw_401, gw_200]), \
         patch("app.main.auth.get_token", return_value="tok"), \
         patch("app.main.auth.reauthenticate") as mock_reauth:
        resp = client.post("/api/worklist/reset")

    mock_reauth.assert_called_once()
    assert resp.get_json()["platform_reset"] is True


def test_reset_local_state_cleared_even_on_gateway_failure(client):
    """Local worklist is cleared even when gateway call fails."""
    import app.worklist as wl
    # Seed the worklist via the internal _entries dict.
    wl._entries["test-uid"] = {"study_uid": "test-uid", "files_received": 1}

    import requests as _req_mod
    with patch("app.main.requests.post", side_effect=_req_mod.RequestException("gone")), \
         patch("app.main.auth.get_token", return_value="tok"):
        client.post("/api/worklist/reset")

    assert wl.snapshot() == []


# ── /api/scp-results/<sop_instance_uid> ──────────────────────────────────────

os.environ.setdefault("PACS_SCP_AUTOSTART", "0")


def test_scp_result_download_returns_dicom_bytes(client):
    """GET /api/scp-results/<uid> returns application/dicom bytes when found."""
    import app.scp as scp_mod

    raw = b"\x00" * 128 + b"DICM" + b"\x00" * 32  # minimal DICOM-ish bytes
    original = list(scp_mod._results)
    try:
        with scp_mod._lock:
            scp_mod._results.insert(0, {
                "sop_instance_uid": "1.2.test.dl",
                "dicom_bytes": raw,
            })
        resp = client.get("/api/scp-results/1.2.test.dl")
        assert resp.status_code == 200
        assert resp.content_type == "application/dicom"
        assert b"attachment" in resp.headers.get("Content-Disposition", "").encode()
        assert resp.data == raw
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original


def test_scp_result_download_404_when_not_found(client):
    """GET /api/scp-results/<uid> returns 404 when UID is unknown."""
    resp = client.get("/api/scp-results/does.not.exist.uid")
    assert resp.status_code == 404
    assert resp.get_json()["error"] == "not_found"


def test_scp_result_download_404_when_bytes_none(client):
    """GET /api/scp-results/<uid> returns 404 when entry exists but dicom_bytes is None."""
    import app.scp as scp_mod

    original = list(scp_mod._results)
    try:
        with scp_mod._lock:
            scp_mod._results.insert(0, {
                "sop_instance_uid": "1.2.bytes.none",
                "dicom_bytes": None,
            })
        resp = client.get("/api/scp-results/1.2.bytes.none")
        assert resp.status_code == 404
        assert resp.get_json()["error"] == "not_found"
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original


def test_scp_result_download_404_after_scp_reset(client):
    """GET /api/scp-results/<uid> returns 404 after scp.reset()."""
    import app.scp as scp_mod

    original = list(scp_mod._results)
    try:
        with scp_mod._lock:
            scp_mod._results.insert(0, {
                "sop_instance_uid": "1.2.reset.dl",
                "dicom_bytes": b"bytes",
            })
        scp_mod.reset()
        resp = client.get("/api/scp-results/1.2.reset.dl")
        assert resp.status_code == 404
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original


def test_scp_result_download_dotted_uid_routed_correctly(client):
    """Dotted SOP Instance UID in URL path is not truncated by Flask routing."""
    import app.scp as scp_mod

    uid = "1.2.840.10008.5.1.4.1.1.88.11.99.88.77"
    raw = b"dicom-bytes"
    original = list(scp_mod._results)
    try:
        with scp_mod._lock:
            scp_mod._results.insert(0, {
                "sop_instance_uid": uid,
                "dicom_bytes": raw,
            })
        resp = client.get(f"/api/scp-results/{uid}")
        assert resp.status_code == 200
        assert resp.data == raw
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original
