"""Tests for the studies REST API endpoints (Unit 8).

All DB, MinIO, and Redis calls are mocked via FastAPI dependency_overrides.
Background tasks (mark_delivered) run synchronously within the ASGITransport
request cycle, so delivered-status assertions work without extra sleeps.
"""

import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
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
) -> dict:
    return {
        "alias_id": alias_id,
        "status": status,
        "sha256_anonymised": sha256_anonymised,
        "sha256_restored": sha256_restored,
        "created_at": _NOW,
        "updated_at": _NOW,
    }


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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
async def test_list_studies_returns_401_without_token(app):
    """GET /studies without Authorization returns 401."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/studies")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_list_studies_empty_org(app, mock_conn):
    """GET /studies returns empty list when org has no studies."""
    mock_conn.fetch.return_value = []
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/studies", headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 200
    assert resp.json()["studies"] == []


@pytest.mark.asyncio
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


# ── GET /studies/{alias_id} ───────────────────────────────────────────────────


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
async def test_download_anonymised_returns_dicom_bytes(app, mock_conn, mock_minio):
    """GET /studies/{alias_id}/anonymised streams DICOM bytes with correct headers."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID}

    minio_resp = MagicMock()
    minio_resp.read.return_value = b"FAKE_DICOM_BYTES"
    minio_resp.close = MagicMock()
    minio_resp.release_conn = MagicMock()
    mock_minio.get_object.return_value = minio_resp

    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/anonymised",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 200
    assert resp.content == b"FAKE_DICOM_BYTES"
    assert resp.headers["content-type"] == "application/dicom"
    assert f'filename="{ALIAS_ID}.dcm"' in resp.headers["content-disposition"]


@pytest.mark.asyncio
async def test_download_anonymised_triggers_delivered_background_task(app, mock_conn, mock_minio):
    """Background task fires after download and marks study as 'delivered'."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID}

    minio_resp = MagicMock()
    minio_resp.read.return_value = b"DICOM"
    minio_resp.close = MagicMock()
    minio_resp.release_conn = MagicMock()
    mock_minio.get_object.return_value = minio_resp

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


@pytest.mark.asyncio
async def test_second_download_after_delivered_succeeds(app, mock_conn, mock_minio):
    """Re-downloading a study already in 'delivered' status succeeds without error."""
    # Study already delivered — fetchrow returns the row (org ownership check passes)
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID}
    # execute returns UPDATE 0 (status not 'anonymised' anymore — idempotent no-op)
    mock_conn.execute.return_value = "UPDATE 0"

    minio_resp = MagicMock()
    minio_resp.read.return_value = b"DICOM_AGAIN"
    minio_resp.close = MagicMock()
    minio_resp.release_conn = MagicMock()
    mock_minio.get_object.return_value = minio_resp

    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/anonymised",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 200
    assert resp.content == b"DICOM_AGAIN"


@pytest.mark.asyncio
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


@pytest.mark.asyncio
async def test_download_anonymised_file_missing_in_minio(app, mock_conn, mock_minio):
    """GET /{alias_id}/anonymised returns 404 when MinIO object does not exist."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID}

    # S3Error(response, code, message, resource, request_id, host_id)
    s3_error = S3Error(
        MagicMock(), "NoSuchKey", "The specified key does not exist.", "", "", ""
    )
    mock_minio.get_object.side_effect = s3_error

    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            f"/studies/{ALIAS_ID}/anonymised",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "file_not_found"


# ── POST /studies/{alias_id}/restore ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_restore_upload_returns_202_and_enqueues_job(app, mock_conn, mock_minio, mock_redis):
    """POST /studies/{alias_id}/restore returns 202, transitions to 'restoring', enqueues job."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "anonymised"}
    mock_conn.execute.return_value = "UPDATE 1"

    token = _make_token()
    file_content = b"PROCESSED_DICOM"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("processed.dcm", file_content, "application/dicom")},
        )

    assert resp.status_code == 202
    data = resp.json()
    assert data["alias_id"] == ALIAS_ID
    assert data["status"] == "restoring"

    # MinIO received the upload
    mock_minio.put_object.assert_called_once()
    put_call = mock_minio.put_object.call_args
    assert put_call.args[0] == "processed"
    assert ALIAS_ID in put_call.args[1]

    # Redis received the job
    mock_redis.lpush.assert_called_once()
    queue_name, raw_job = mock_redis.lpush.call_args.args
    assert queue_name == "restore_jobs"
    job = json.loads(raw_job)
    assert job["alias_id"] == ALIAS_ID
    assert job["org_id"] == ORG_ID
    assert "s3_key" in job
    assert "actor" in job


@pytest.mark.asyncio
async def test_restore_upload_from_delivered_status_succeeds(app, mock_conn, mock_minio, mock_redis):
    """POST /studies/{alias_id}/restore from 'delivered' status (also valid) returns 202."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "delivered"}
    mock_conn.execute.return_value = "UPDATE 1"

    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("processed.dcm", b"DICOM", "application/dicom")},
        )

    assert resp.status_code == 202


@pytest.mark.asyncio
async def test_restore_upload_returns_409_for_received_status(app, mock_conn):
    """POST /studies/{alias_id}/restore for a 'received' study returns 409 Conflict."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "received"}
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("processed.dcm", b"DICOM", "application/dicom")},
        )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "invalid_status"


@pytest.mark.asyncio
async def test_restore_upload_returns_409_for_anonymising_status(app, mock_conn):
    """POST /studies/{alias_id}/restore for an 'anonymising' study returns 409 Conflict."""
    mock_conn.fetchrow.return_value = {"alias_id": ALIAS_ID, "status": "anonymising"}
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("processed.dcm", b"DICOM", "application/dicom")},
        )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "invalid_status"


@pytest.mark.asyncio
async def test_restore_upload_not_found_returns_404(app, mock_conn):
    """POST /studies/{alias_id}/restore for non-existent study returns 404."""
    mock_conn.fetchrow.return_value = None
    token = _make_token()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("processed.dcm", b"DICOM", "application/dicom")},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "study_not_found"


@pytest.mark.asyncio
async def test_restore_upload_returns_401_without_token(app):
    """POST /studies/{alias_id}/restore without Authorization returns 401."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/studies/{ALIAS_ID}/restore",
            files={"file": ("processed.dcm", b"DICOM", "application/dicom")},
        )
    assert resp.status_code == 401
