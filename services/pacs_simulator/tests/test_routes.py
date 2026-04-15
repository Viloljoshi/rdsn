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
