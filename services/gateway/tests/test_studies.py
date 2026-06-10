"""Tests for the studies REST API endpoints (Unit 8, extended in Unit 6).

All DB, MinIO, and Redis calls are mocked via FastAPI dependency_overrides.
Background tasks (mark_delivered) run synchronously within the ASGITransport
request cycle, so delivered-status assertions work without extra sleeps.
"""

import io
import json
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from minio.error import S3Error

JWT_SECRET = "test_gateway_secret_32_bytes_xyz!"
ALIAS_ID = "550e8400-e29b-41d4-a716-446655440000"
OTHER_ALIAS_ID = "660e8400-e29b-41d4-a716-446655440000"
ORG_ID = "demo-org"
OTHER_ORG = "other-org"
STUDY_UID = "1.2.840.10008.5.1.4.1.1.2.1.20240101"

_NOW = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_token(org_id: str = ORG_ID, role: str = "admin") -> str:
    now = datetime.now(tz=timezone.utc)
    payload = {
        "sub": "admin",
        "org_id": org_id,
        "role": role,
        "iat": now,
        "exp": now + timedelta(hours=1),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def _make_pool(conn: AsyncMock) -> MagicMock:
    """Wrap a mock conn in an async-context-manager pool."""
    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield conn

    pool.acquire = _acquire
    return pool


def _study_row(
    alias_id: str = ALIAS_ID,
    status: str = "anonymised",
    sha256_anonymised: str = "abc123",
    sha256_restored: str | None = None,
    files_received: int = 3,
) -> dict:
    return {
        "alias_id": alias_id,
        "status": status,
        "sha256_anonymised": sha256_anonymised,
        "sha256_restored": sha256_restored,
        "files_received": files_received,
        "created_at": _NOW,
        "updated_at": _NOW,
    }


def _make_minio_object(object_name: str) -> MagicMock:
    """Create a mock MinIO Object with a given object_name."""
    obj = MagicMock()
    obj.object_name = object_name
    return obj


def _make_minio_stream_response(content: bytes) -> MagicMock:
    """Create a mock urllib3 response that streams fixed content in one chunk."""
    resp = MagicMock()
    resp.stream.return_value = iter([content])
    resp.close = MagicMock()
    resp.release_conn = MagicMock()
    return resp


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def mock_conn() -> AsyncMock:
    conn = AsyncMock()
    conn.execute.return_value = "UPDATE 1"
    return conn


@pytest.fixture
def mock_minio() -> MagicMock:
    return MagicMock()


@pytest.fixture
def mock_redis() -> MagicMock:
    return MagicMock()


@pytest.fixture
def app(monkeypatch, mock_conn, mock_minio, mock_redis):
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("FRONTEND_ORIGIN", "http://localhost:3001")
    monkeypatch.setenv("AUTH_SERVICE_URL", "http://auth:8001")

    from app import db, minio_client, redis_client
    from app.main import create_app

    application = create_app()
    pool = _make_pool(mock_conn)
    application.dependency_overrides[db.get_pool] = lambda: pool
    application.dependency_overrides[minio_client.get_client] = lambda: mock_minio
    application.dependency_overrides[redis_client.get_client] = lambda: mock_redis
    return application


# ── GET /studies ──────────────────────────────────────────────────────────────


async def test_list_studies_returns_alias_id_not_study_uid(app, mock_conn):
    """GET /studies returns alias_id only — study_instance_uid must NOT be present."""
    mock_conn.fetch.return_value = [_study_row()]
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/studies", headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 200
    data = resp.json()
    assert "studies" in data
    assert len(data["studies"]) == 1
    study = data["studies"][0]
    assert study["alias_id"] == ALIAS_ID
    assert "study_instance_uid" not in study


async def test_list_studies_returns_401_without_token(app):
    """GET /studies without Authorization returns 401."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/studies")
    assert resp.status_code == 401


async def test_list_studies_empty_org(app, mock_conn):
    """GET /studies returns empty list when org has no studies."""
    mock_conn.fetch.return_value = []
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/studies", headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 200
    assert resp.json()["studies"] == []


async def test_list_studies_pagination_params(app, mock_conn):
    """GET /studies?page=2&limit=5 passes correct offset to the query."""
    mock_conn.fetch.return_value = []
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            "/studies?page=2&limit=5", headers={"Authorization": f"Bearer {token}"}
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["page"] == 2
    assert data["limit"] == 5
    # Verify fetch was called with offset=5 (page=2, limit=5 → offset=(2-1)*5=5)
    call_args = mock_conn.fetch.call_args
    assert call_args.args[2] == 5   # limit arg
    assert call_args.args[3] == 5   # offset arg


async def test_list_studies_includes_files_received(app, mock_conn):
    """GET /studies response includes files_received field for each study."""
    mock_conn.fetch.return_value = [_study_row(files_received=7)]
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/studies", headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 200
    data = resp.json()
    assert len(data["studies"]) == 1
    study = data["studies"][0]
    assert "files_received" in study
    assert study["files_received"] == 7


# ── GET /studies/{alias_id} ───────────────────────────────────────────────────


async def test_get_study_returns_detail(app, mock_conn):
    """GET /studies/{alias_id} returns study detail without study_instance_uid."""
    mock_conn.fetchrow.return_value = _study_row()
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}", headers={"Authorization": f"Bearer {token}"}
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["alias_id"] == ALIAS_ID
    assert data["status"] == "anonymised"
    assert data["sha256_anonymised"] == "abc123"
    assert "study_instance_uid" not in data


async def test_get_study_returns_files_received(app, mock_conn):
    """GET /studies/{alias_id} returns files_received field."""
    mock_conn.fetchrow.return_value = _study_row(files_received=5)
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}", headers={"Authorization": f"Bearer {token}"}
        )

    assert resp.status_code == 200
    data = resp.json()
    assert "files_received" in data
    assert data["files_received"] == 5


async def test_get_study_cross_org_returns_404(app, mock_conn):
    """GET /studies/{alias_id} belonging to a different org returns 404 (not 403)."""
    mock_conn.fetchrow.return_value = None  # org_id mismatch → no row found
    token = _make_token(org_id=OTHER_ORG)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}", headers={"Authorization": f"Bearer {token}"}
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "study_not_found"


async def test_get_study_not_found_returns_404(app, mock_conn):
    """GET /studies/{alias_id} for non-existent alias returns 404."""
    mock_conn.fetchrow.return_value = None
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{OTHER_ALIAS_ID}", headers={"Authorization": f"Bearer {token}"}
        )

    assert resp.status_code == 404


# ── GET /studies/{alias_id}/anonymised ───────────────────────────────────────


async def test_download_anonymised_returns_zip_headers(app, mock_conn, mock_minio):
    """GET /{alias_id}/anonymised returns Content-Type: application/zip with correct headers."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "study_instance_uid": STUDY_UID}

    obj = _make_minio_object(f"{ORG_ID}/{ALIAS_ID}/file1.dcm")
    mock_minio.list_objects.return_value = [obj]
    mock_minio.get_object.return_value = _make_minio_stream_response(b"FAKE_DCM_1")

    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/anonymised",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    assert resp.headers["content-disposition"] == f'attachment; filename="study_{ALIAS_ID}.zip"'
    assert resp.headers["x-accel-buffering"] == "no"


async def test_download_anonymised_returns_valid_zip_with_all_files(app, mock_conn, mock_minio):
    """GET /{alias_id}/anonymised returns a valid ZIP containing all anonymised files."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "study_instance_uid": STUDY_UID}

    file1_content = b"DICOM_BYTES_FILE_ONE"
    file2_content = b"DICOM_BYTES_FILE_TWO"

    obj1 = _make_minio_object(f"{ORG_ID}/{ALIAS_ID}/file1.dcm")
    obj2 = _make_minio_object(f"{ORG_ID}/{ALIAS_ID}/file2.dcm")
    mock_minio.list_objects.return_value = [obj1, obj2]

    stream_resp1 = _make_minio_stream_response(file1_content)
    stream_resp2 = _make_minio_stream_response(file2_content)
    mock_minio.get_object.side_effect = [stream_resp1, stream_resp2]

    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/anonymised",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 200

    # Verify the response body is a valid ZIP containing both files
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    names = zf.namelist()
    assert "file1.dcm" in names
    assert "file2.dcm" in names
    assert zf.read("file1.dcm") == file1_content
    assert zf.read("file2.dcm") == file2_content


async def test_download_anonymised_no_files_returns_404(app, mock_conn, mock_minio):
    """GET /{alias_id}/anonymised returns 404 when list_objects returns no files."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "study_instance_uid": STUDY_UID}
    mock_minio.list_objects.return_value = []

    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/anonymised",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "file_not_found"


async def test_download_anonymised_triggers_delivered_background_task(app, mock_conn, mock_minio, mock_redis):
    """Background task fires after download and marks study as 'delivered'."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "study_instance_uid": STUDY_UID}

    obj = _make_minio_object(f"{ORG_ID}/{ALIAS_ID}/file1.dcm")
    mock_minio.list_objects.return_value = [obj]
    mock_minio.get_object.return_value = _make_minio_stream_response(b"DICOM")

    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/anonymised",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 200
    # Background task must have called conn.execute with the delivered status update
    mock_conn.execute.assert_called_once()
    call_sql = mock_conn.execute.call_args.args[0]
    assert "delivered" in call_sql.lower() or "delivered" in str(mock_conn.execute.call_args)
    # publish_study_status now uses HTTP POST (not Redis publish) — no redis.publish assertion


async def test_second_download_after_delivered_succeeds(app, mock_conn, mock_minio):
    """Re-downloading a study already in 'delivered' status succeeds without error."""
    # Study already delivered — fetchrow returns the row (org ownership check passes)
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "study_instance_uid": STUDY_UID}
    # execute returns UPDATE 0 (status not 'anonymised' anymore — idempotent no-op)
    mock_conn.execute.return_value = "UPDATE 0"

    obj = _make_minio_object(f"{ORG_ID}/{ALIAS_ID}/file1.dcm")
    mock_minio.list_objects.return_value = [obj]
    mock_minio.get_object.return_value = _make_minio_stream_response(b"DICOM_AGAIN")

    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/anonymised",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 200
    # Content is a streaming ZIP — verify it is a valid ZIP with the expected file
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    assert "file1.dcm" in zf.namelist()
    assert zf.read("file1.dcm") == b"DICOM_AGAIN"


async def test_download_anonymised_study_not_found(app, mock_conn):
    """GET /{alias_id}/anonymised returns 404 when study not in caller's org."""
    mock_conn.fetchrow.return_value = None
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/anonymised",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "study_not_found"


# ── POST /studies/{alias_id}/deliver ─────────────────────────────────────────


async def test_deliver_study_returns_202_when_anonymised(app, mock_conn, mock_redis):
    """POST /studies/{id}/deliver with status='anonymised' returns 202 and pushes to deliver_jobs."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "anonymised", "study_instance_uid": STUDY_UID}
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/deliver",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "destination_ae": "REMOTE_PACS",
                "destination_host": "192.168.1.100",
                "destination_port": 11112,
            },
        )

    assert resp.status_code == 202
    assert resp.json()["message"] == "delivery queued"

    mock_redis.rpush.assert_called_once()
    queue_name, raw_job = mock_redis.rpush.call_args.args
    assert queue_name == "deliver_jobs"
    job = json.loads(raw_job)
    assert job["alias_id"] == ALIAS_ID
    assert job["org_id"] == ORG_ID
    assert job["destination_ae"] == "REMOTE_PACS"
    assert job["destination_host"] == "192.168.1.100"
    assert job["destination_port"] == 11112
    assert job["protocol"] == "cstore"
    assert "actor" in job


async def test_deliver_study_dicomweb_returns_202(app, mock_conn, mock_redis):
    """POST /deliver with protocol=dicomweb + HTTPS URL returns 202 and enqueues a STOW job."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "anonymised", "study_instance_uid": STUDY_UID}
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/deliver",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "protocol": "dicomweb",
                "destination_url": "https://pacs.example.com/dicomweb",
            },
        )

    assert resp.status_code == 202
    job = json.loads(mock_redis.rpush.call_args.args[1])
    assert job["protocol"] == "dicomweb"
    assert job["destination_url"] == "https://pacs.example.com/dicomweb"


async def test_deliver_study_dicomweb_rejects_non_https(app, mock_conn, mock_redis):
    """POST /deliver with protocol=dicomweb and a non-HTTPS URL is rejected 422."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "anonymised", "study_instance_uid": STUDY_UID}
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/deliver",
            headers={"Authorization": f"Bearer {token}"},
            json={"protocol": "dicomweb", "destination_url": "http://pacs.example.com/dicomweb"},
        )

    assert resp.status_code == 422
    mock_redis.rpush.assert_not_called()


async def test_deliver_study_returns_202_when_already_delivered(app, mock_conn, mock_redis):
    """POST /studies/{id}/deliver when status='delivered' returns 202 (re-delivery allowed)."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "delivered", "study_instance_uid": STUDY_UID}
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/deliver",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "destination_ae": "REMOTE_PACS",
                "destination_host": "192.168.1.100",
                "destination_port": 11112,
            },
        )

    assert resp.status_code == 202
    assert resp.json()["message"] == "delivery queued"


async def test_deliver_study_returns_409_for_receiving_status(app, mock_conn):
    """POST /studies/{id}/deliver when status='receiving' returns 409."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "receiving", "study_instance_uid": STUDY_UID}
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/deliver",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "destination_ae": "REMOTE_PACS",
                "destination_host": "192.168.1.100",
                "destination_port": 11112,
            },
        )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "invalid_status"


async def test_deliver_study_not_found_returns_404(app, mock_conn):
    """POST /studies/{id}/deliver for non-existent study returns 404."""
    mock_conn.fetchrow.return_value = None
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/deliver",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "destination_ae": "REMOTE_PACS",
                "destination_host": "192.168.1.100",
                "destination_port": 11112,
            },
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "study_not_found"


async def test_deliver_study_returns_401_without_token(app):
    """POST /studies/{id}/deliver without Authorization returns 401."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/deliver",
            json={
                "destination_ae": "REMOTE_PACS",
                "destination_host": "192.168.1.100",
                "destination_port": 11112,
            },
        )
    assert resp.status_code == 401


# ── POST /studies/{alias_id}/restore ─────────────────────────────────────────


async def test_restore_upload_returns_202_and_enqueues_job(app, mock_conn, mock_minio, mock_redis):
    """POST /studies/{alias_id}/restore returns 202, transitions to 'restoring', enqueues job."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "anonymised", "study_instance_uid": STUDY_UID, "alias_study_uid": "1.2.999.alias"}
    mock_conn.execute.return_value = "UPDATE 1"

    token = _make_token()

    # Build a minimal valid ZIP in memory for the upload
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("file1.dcm", b"PROCESSED_DICOM_1")
    zip_bytes = zip_buf.getvalue()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("restore.zip", zip_bytes, "application/zip")},
        )

    assert resp.status_code == 202
    data = resp.json()
    assert data["alias_id"] == ALIAS_ID
    assert data["status"] == "restoring"

    # MinIO received the upload
    mock_minio.put_object.assert_called_once()
    put_call = mock_minio.put_object.call_args
    assert put_call.args[0] == "processed"
    assert put_call.args[1] == f"processed/{ORG_ID}/{ALIAS_ID}/restore.zip"

    # Redis received the job on the restore_jobs queue
    mock_redis.rpush.assert_called_once()
    queue_name, raw_job = mock_redis.rpush.call_args.args
    assert queue_name == "restore_jobs"
    job = json.loads(raw_job)
    assert job["alias_id"] == ALIAS_ID
    assert job["org_id"] == ORG_ID
    assert job["zip_s3_key"] == f"processed/{ORG_ID}/{ALIAS_ID}/restore.zip"
    assert "actor" in job
    # publish_study_status now uses HTTP POST (not Redis publish) — no redis.publish assertion


async def test_restore_upload_from_delivered_status_succeeds(
    app, mock_conn, mock_minio, mock_redis
):
    """POST /studies/{alias_id}/restore from 'delivered' status (also valid) returns 202."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "delivered", "study_instance_uid": STUDY_UID, "alias_study_uid": "1.2.999.alias"}
    mock_conn.execute.return_value = "UPDATE 1"

    token = _make_token()

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("file1.dcm", b"DICOM")
    zip_bytes = zip_buf.getvalue()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("restore.zip", zip_bytes, "application/zip")},
        )

    assert resp.status_code == 202


async def test_restore_upload_returns_409_when_already_restoring(app, mock_conn):
    """POST /studies/{alias_id}/restore when status='restoring' returns 409."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "restoring", "study_instance_uid": STUDY_UID, "alias_study_uid": "1.2.999.alias"}
    token = _make_token()

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("file1.dcm", b"DICOM")
    zip_bytes = zip_buf.getvalue()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("restore.zip", zip_bytes, "application/zip")},
        )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "invalid_status"


async def test_restore_upload_returns_409_for_received_status(app, mock_conn):
    """POST /studies/{alias_id}/restore for a 'received' study returns 409 Conflict."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "received", "study_instance_uid": STUDY_UID, "alias_study_uid": "1.2.999.alias"}
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("restore.zip", b"FAKECONTENT", "application/zip")},
        )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "invalid_status"


async def test_restore_upload_returns_409_for_anonymising_status(app, mock_conn):
    """POST /studies/{alias_id}/restore for an 'anonymising' study returns 409 Conflict."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "anonymising", "study_instance_uid": STUDY_UID, "alias_study_uid": "1.2.999.alias"}
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("restore.zip", b"FAKECONTENT", "application/zip")},
        )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "invalid_status"


async def test_restore_upload_returns_422_for_verify_mode_study(app, mock_conn):
    """POST /studies/{alias_id}/restore returns 422 for verify-mode studies (alias_study_uid IS NULL)."""
    mock_conn.fetchrow.return_value = {
        "alias_id": ALIAS_ID, "status": "anonymised", "study_instance_uid": STUDY_UID,
        "alias_study_uid": None,  # verify-mode: no PHI mapping exists
    }
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("restore.zip", b"FAKECONTENT", "application/zip")},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "restore_not_supported"


async def test_restore_upload_not_found_returns_404(app, mock_conn):
    """POST /studies/{alias_id}/restore for non-existent study returns 404."""
    mock_conn.fetchrow.return_value = None
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("restore.zip", b"FAKECONTENT", "application/zip")},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "study_not_found"


async def test_restore_upload_returns_401_without_token(app):
    """POST /studies/{alias_id}/restore without Authorization returns 401."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            files={"file": ("restore.zip", b"FAKECONTENT", "application/zip")},
        )
    assert resp.status_code == 401


# ── GET /studies/{alias_id}/restored ─────────────────────────────────────────


def _restored_row(alias_id: str = ALIAS_ID) -> dict:
    """DB row for a study in 'restored' status."""
    return {"alias_id": alias_id, "status": "restored", "study_instance_uid": STUDY_UID}


async def test_download_restored_returns_zip_headers(app, mock_conn, mock_minio):
    """GET /{alias_id}/restored returns 200 with correct Content-Type and headers."""
    mock_conn.fetchrow.return_value = _restored_row()
    obj = _make_minio_object(f"processed/{ORG_ID}/{ALIAS_ID}/restored/0001.dcm")
    mock_minio.list_objects.return_value = [obj]
    mock_minio.get_object.return_value = _make_minio_stream_response(b"FAKE_RESTORE_DCM")
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/restored",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    assert resp.headers["content-disposition"] == f'attachment; filename="study_{ALIAS_ID}_restored.zip"'
    assert resp.headers["x-accel-buffering"] == "no"


async def test_download_restored_streams_zip_bytes(app, mock_conn, mock_minio):
    """GET /{alias_id}/restored assembles a ZIP from individual restored files."""
    dcm_content = b"DICOM_RESTORED_BYTES"
    mock_conn.fetchrow.return_value = _restored_row()
    obj = _make_minio_object(f"processed/{ORG_ID}/{ALIAS_ID}/restored/0001.dcm")
    mock_minio.list_objects.return_value = [obj]
    mock_minio.get_object.return_value = _make_minio_stream_response(dcm_content)
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/restored",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 200
    # Response is a streaming ZIP containing the restored .dcm file
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    assert "0001.dcm" in zf.namelist()
    assert zf.read("0001.dcm") == dcm_content
    # Verify correct bucket and key were fetched
    mock_minio.get_object.assert_called_once_with(
        "processed", f"processed/{ORG_ID}/{ALIAS_ID}/restored/0001.dcm"
    )


async def test_download_restored_study_not_found(app, mock_conn):
    """GET /{alias_id}/restored returns 404 study_not_found when study is missing."""
    mock_conn.fetchrow.return_value = None
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/restored",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "study_not_found"


async def test_download_restored_wrong_status_returns_404(app, mock_conn):
    """GET /{alias_id}/restored returns 404 when study is not in 'restored' status."""
    mock_conn.fetchrow.return_value = {
        "alias_id": ALIAS_ID,
        "status": "anonymised",
        "study_instance_uid": STUDY_UID,
    }
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/restored",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "study_not_restored"


async def test_download_restored_file_not_found_in_minio(app, mock_conn, mock_minio):
    """GET /{alias_id}/restored returns 404 file_not_found when ZIP is missing from MinIO."""
    mock_conn.fetchrow.return_value = _restored_row()
    mock_minio.get_object.side_effect = S3Error(
        MagicMock(), "NoSuchKey", "The specified key does not exist", None, None, None
    )
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/restored",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "file_not_found"


async def test_download_restored_returns_401_without_token(app):
    """GET /{alias_id}/restored without Authorization returns 401."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/studies/{ALIAS_ID}/restored")

    assert resp.status_code == 401


async def test_download_restored_triggers_audit_background_task(app, mock_conn, mock_minio):
    """Successful download fires a study.restored_downloaded audit event."""
    mock_conn.fetchrow.return_value = _restored_row()
    obj = _make_minio_object(f"processed/{ORG_ID}/{ALIAS_ID}/restored/0001.dcm")
    mock_minio.list_objects.return_value = [obj]
    mock_minio.get_object.return_value = _make_minio_stream_response(b"DICOM")
    token = _make_token()

    with patch("app.routers.studies.httpx.AsyncClient") as mock_http_cls:
        mock_http_client = AsyncMock()
        mock_http_cls.return_value.__aenter__ = AsyncMock(return_value=mock_http_client)
        mock_http_cls.return_value.__aexit__ = AsyncMock(return_value=False)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get(
                f"/studies/{ALIAS_ID}/restored",
                headers={"Authorization": f"Bearer {token}"},
            )

    assert resp.status_code == 200
    mock_http_client.post.assert_called_once()
    call_kwargs = mock_http_client.post.call_args
    payload = call_kwargs.kwargs.get("json") or call_kwargs.args[1] if len(call_kwargs.args) > 1 else call_kwargs.kwargs["json"]
    assert payload["event_type"] == "study.restored_downloaded"
    assert payload["org_id"] == ORG_ID
    assert payload["alias_id"] == ALIAS_ID
    assert payload["actor"] == "admin"


async def test_download_restored_redownload_succeeds(app, mock_conn, mock_minio):
    """Re-downloading a restored study succeeds — no status mutation means idempotent reads."""
    mock_conn.fetchrow.return_value = _restored_row()
    dcm_content = b"DICOM_CONTENT"
    obj = _make_minio_object(f"processed/{ORG_ID}/{ALIAS_ID}/restored/0001.dcm")
    mock_minio.list_objects.return_value = [obj]
    mock_minio.get_object.return_value = _make_minio_stream_response(dcm_content)
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp1 = await client.get(
            f"/studies/{ALIAS_ID}/restored",
            headers={"Authorization": f"Bearer {token}"},
        )

    mock_minio.get_object.return_value = _make_minio_stream_response(dcm_content)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp2 = await client.get(
            f"/studies/{ALIAS_ID}/restored",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp1.status_code == 200
    assert resp2.status_code == 200
    assert resp1.content == resp2.content


# ── PATCH /studies/{alias_id}/unblock ─────────────────────────────────────────


def _blocked_row(
    alias_id: str = ALIAS_ID,
    study_uid: str = STUDY_UID,
) -> dict:
    return {
        "alias_id": alias_id,
        "status": "blocked",
        "study_instance_uid": study_uid,
    }


async def test_unblock_returns_200_and_enqueues_anon_job(app, mock_conn, mock_redis):
    """PATCH /studies/{id}/unblock → 200, study transitions to received, job queued."""
    mock_conn.fetchrow.return_value = _blocked_row()
    mock_conn.execute.return_value = "UPDATE 1"

    token = _make_token(role="admin")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.patch(
            f"/studies/{ALIAS_ID}/unblock",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["alias_id"] == ALIAS_ID
    assert body["status"] == "received"

    mock_redis.rpush.assert_called_once()
    call_args = mock_redis.rpush.call_args
    queue_name = call_args[0][0]
    job_payload = json.loads(call_args[0][1])
    assert queue_name == "anon_jobs"
    assert job_payload["org_id"] == ORG_ID
    assert job_payload["study_uid"] == STUDY_UID
    # force_anonymise=True must be present so anon_engine skips the verify check
    # and runs full anonymisation (needed for blocked verify-mode studies).
    assert job_payload["force_anonymise"] is True


async def test_unblock_404_for_unknown_alias(app, mock_conn):
    """PATCH /studies/{id}/unblock → 404 when alias_id not found."""
    mock_conn.fetchrow.return_value = None

    token = _make_token(role="admin")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.patch(
            f"/studies/{ALIAS_ID}/unblock",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "study_not_found"


async def test_unblock_409_when_not_blocked(app, mock_conn):
    """PATCH /studies/{id}/unblock → 409 when study is not in blocked status."""
    mock_conn.fetchrow.return_value = {
        "alias_id": ALIAS_ID,
        "status": "anonymised",
        "study_instance_uid": STUDY_UID,
    }

    token = _make_token(role="admin")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.patch(
            f"/studies/{ALIAS_ID}/unblock",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "not_blocked"


async def test_unblock_409_concurrent_race(app, mock_conn):
    """PATCH /studies/{id}/unblock → 409 when UPDATE 0 (concurrent unblock race)."""
    mock_conn.fetchrow.return_value = _blocked_row()
    mock_conn.execute.return_value = "UPDATE 0"

    token = _make_token(role="admin")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.patch(
            f"/studies/{ALIAS_ID}/unblock",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 409


async def test_unblock_rollback_on_rpush_failure(app, mock_conn, mock_redis):
    """PATCH unblock rolls back status to blocked when rpush raises."""
    mock_conn.fetchrow.return_value = _blocked_row()
    mock_conn.execute.return_value = "UPDATE 1"
    mock_redis.rpush.side_effect = Exception("Redis connection refused")

    token = _make_token(role="admin")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.patch(
            f"/studies/{ALIAS_ID}/unblock",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 500
    assert resp.json()["error"]["code"] == "queue_error"
    # Rollback UPDATE must have been called: first UPDATE sets received, second rolls back
    assert mock_conn.execute.call_count == 2
