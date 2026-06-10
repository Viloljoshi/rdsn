"""Tests for POST /results/{alias_id} — AI result webhook endpoint."""

import hashlib
import hmac
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from shared.crypto import encrypt_phi

JWT_SECRET = "test_gateway_secret_32_bytes_xyz!"
ALIAS_ID = "550e8400-e29b-41d4-a716-446655440000"
ORG_ID = "demo-org"
DEST_ID = 42
WEBHOOK_SECRET = "super-secret-webhook-key"

# 44-char base64-encoded 32-byte AES key (all zeros for tests).
_TEST_ENC_KEY_B64 = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
import base64
_TEST_ENC_KEY = base64.b64decode(_TEST_ENC_KEY_B64)


def _encrypt(plaintext: str) -> tuple[bytes, bytes]:
    return encrypt_phi(plaintext.encode(), _TEST_ENC_KEY)


def _hmac_sig(body: bytes, secret: str = WEBHOOK_SECRET) -> str:
    """Compute X-Signature-SHA256 header value."""
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _make_pool(conn: AsyncMock) -> MagicMock:
    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield conn

    pool.acquire = _acquire
    return pool


@pytest.fixture
def mock_conn() -> AsyncMock:
    return AsyncMock()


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
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", _TEST_ENC_KEY_B64)

    from app import db, minio_client, redis_client
    from app.main import create_app

    application = create_app()
    pool = _make_pool(mock_conn)
    application.dependency_overrides[db.get_pool] = lambda: pool
    application.dependency_overrides[minio_client.get_client] = lambda: mock_minio
    application.dependency_overrides[redis_client.get_client] = lambda: mock_redis
    return application


# ── Helpers ───────────────────────────────────────────────────────────────────


def _study_row(status: str = "forwarded", edge_id=None) -> dict:
    return {
        "org_id": ORG_ID,
        "status": status,
        "matched_destination_id": DEST_ID,
        "edge_id": edge_id,
    }


def _dest_row() -> dict:
    enc, nonce = _encrypt(WEBHOOK_SECRET)
    return {
        "webhook_secret_encrypted": enc,
        "webhook_secret_nonce": nonce,
    }


# ── Happy path: HMAC auth ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_webhook_accepts_valid_hmac_and_stores_result(app, mock_conn, mock_minio, mock_redis):
    """Valid HMAC signature → 200, result stored in MinIO, reidentify_job enqueued."""
    payload = b"FAKE_DICOM_RESULT"
    mock_conn.fetchrow.side_effect = [_study_row(), _dest_row()]
    mock_conn.execute = AsyncMock()

    with patch("app.routers.results._gateway_settings") as mock_settings:
        mock_settings.return_value.credentials_encryption_key = _TEST_ENC_KEY_B64

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                f"/results/{ALIAS_ID}",
                content=payload,
                headers={"X-Signature-SHA256": _hmac_sig(payload)},
            )

    assert resp.status_code == 200
    assert resp.json() == {"status": "accepted"}
    mock_minio.put_object.assert_called_once()
    mock_redis.rpush.assert_called_once()
    # Verify the enqueued job contains expected fields
    job = json.loads(mock_redis.rpush.call_args.args[1])
    assert job["alias_id"] == ALIAS_ID
    assert job["org_id"] == ORG_ID
    assert "result_key" in job


@pytest.mark.asyncio
async def test_webhook_accepts_valid_bearer_token(app, mock_conn, mock_minio, mock_redis):
    """Valid Bearer token → 200."""
    payload = b"RESULT_BYTES"
    mock_conn.fetchrow.side_effect = [_study_row(), _dest_row()]
    mock_conn.execute = AsyncMock()

    with patch("app.routers.results._gateway_settings") as mock_settings:
        mock_settings.return_value.credentials_encryption_key = _TEST_ENC_KEY_B64

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                f"/results/{ALIAS_ID}",
                content=payload,
                headers={"Authorization": f"Bearer {WEBHOOK_SECRET}"},
            )

    assert resp.status_code == 200


# ── DICOM detection ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_webhook_detects_dicom_payload_and_uses_dcm_extension(app, mock_conn, mock_minio, mock_redis):
    """DICOM payload (DICM magic) results in result.dcm MinIO key."""
    dicom_payload = b"\x00" * 128 + b"DICM" + b"\x00" * 100
    mock_conn.fetchrow.side_effect = [_study_row(), _dest_row()]
    mock_conn.execute = AsyncMock()

    with patch("app.routers.results._gateway_settings") as mock_settings:
        mock_settings.return_value.credentials_encryption_key = _TEST_ENC_KEY_B64

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                f"/results/{ALIAS_ID}",
                content=dicom_payload,
                headers={"X-Signature-SHA256": _hmac_sig(dicom_payload)},
            )

    assert resp.status_code == 200
    job = json.loads(mock_redis.rpush.call_args.args[1])
    assert job["is_dicom"] is True
    assert job["result_key"].endswith(".dcm")


@pytest.mark.asyncio
async def test_webhook_detects_non_dicom_payload_uses_bin_extension(app, mock_conn, mock_minio, mock_redis):
    """Non-DICOM payload results in result.bin MinIO key."""
    payload = b"NOT_DICOM_BYTES" * 10
    mock_conn.fetchrow.side_effect = [_study_row(), _dest_row()]
    mock_conn.execute = AsyncMock()

    with patch("app.routers.results._gateway_settings") as mock_settings:
        mock_settings.return_value.credentials_encryption_key = _TEST_ENC_KEY_B64

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                f"/results/{ALIAS_ID}",
                content=payload,
                headers={"X-Signature-SHA256": _hmac_sig(payload)},
            )

    assert resp.status_code == 200
    job = json.loads(mock_redis.rpush.call_args.args[1])
    assert job["is_dicom"] is False
    assert job["result_key"].endswith(".bin")


# ── Auth failure paths ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_webhook_rejects_invalid_hmac(app, mock_conn, mock_minio, mock_redis):
    """Invalid HMAC signature → 401."""
    payload = b"RESULT"
    mock_conn.fetchrow.side_effect = [_study_row(), _dest_row()]

    with patch("app.routers.results._gateway_settings") as mock_settings:
        mock_settings.return_value.credentials_encryption_key = _TEST_ENC_KEY_B64

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                f"/results/{ALIAS_ID}",
                content=payload,
                headers={"X-Signature-SHA256": "sha256=deadbeef"},
            )

    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"
    mock_redis.rpush.assert_not_called()


@pytest.mark.asyncio
async def test_webhook_rejects_wrong_bearer_token(app, mock_conn, mock_minio, mock_redis):
    """Wrong Bearer token → 401."""
    payload = b"RESULT"
    mock_conn.fetchrow.side_effect = [_study_row(), _dest_row()]

    with patch("app.routers.results._gateway_settings") as mock_settings:
        mock_settings.return_value.credentials_encryption_key = _TEST_ENC_KEY_B64

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                f"/results/{ALIAS_ID}",
                content=payload,
                headers={"Authorization": "Bearer wrong-secret"},
            )

    assert resp.status_code == 401
    mock_redis.rpush.assert_not_called()


@pytest.mark.asyncio
async def test_webhook_rejects_no_auth_headers(app, mock_conn, mock_minio, mock_redis):
    """No auth headers → 401."""
    payload = b"RESULT"
    mock_conn.fetchrow.side_effect = [_study_row(), _dest_row()]

    with patch("app.routers.results._gateway_settings") as mock_settings:
        mock_settings.return_value.credentials_encryption_key = _TEST_ENC_KEY_B64

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(f"/results/{ALIAS_ID}", content=payload)

    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_webhook_returns_401_for_unknown_alias_id(app, mock_conn, mock_minio, mock_redis):
    """Unknown alias_id returns 401 (not 404) to prevent enumeration."""
    mock_conn.fetchrow.return_value = None

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            f"/results/{ALIAS_ID}",
            content=b"DATA",
            headers={"Authorization": "Bearer something"},
        )

    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"


@pytest.mark.asyncio
async def test_webhook_returns_401_when_no_matched_destination(app, mock_conn, mock_minio, mock_redis):
    """alias_id with no matched_destination_id → 401."""
    mock_conn.fetchrow.return_value = {
        "org_id": ORG_ID,
        "status": "forwarded",
        "matched_destination_id": None,
    }

    with patch("app.routers.results._gateway_settings") as mock_settings:
        mock_settings.return_value.credentials_encryption_key = _TEST_ENC_KEY_B64

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                f"/results/{ALIAS_ID}",
                content=b"DATA",
                headers={"Authorization": "Bearer something"},
            )

    assert resp.status_code == 401


# ── Status validation ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_webhook_returns_409_when_study_not_forwarded(app, mock_conn, mock_minio, mock_redis):
    """Study not in 'forwarded' status → 409."""
    payload = b"RESULT"
    mock_conn.fetchrow.side_effect = [_study_row(status="anonymised"), _dest_row()]

    with patch("app.routers.results._gateway_settings") as mock_settings:
        mock_settings.return_value.credentials_encryption_key = _TEST_ENC_KEY_B64

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                f"/results/{ALIAS_ID}",
                content=payload,
                headers={"X-Signature-SHA256": _hmac_sig(payload)},
            )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "study_not_forwarded"
    mock_redis.rpush.assert_not_called()


# ── Status update and enqueue ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_webhook_updates_status_to_results_received(app, mock_conn, mock_minio, mock_redis):
    """Successful webhook call updates study status to results_received."""
    payload = b"RESULT"
    mock_conn.fetchrow.side_effect = [_study_row(), _dest_row()]
    mock_conn.execute = AsyncMock()

    with patch("app.routers.results._gateway_settings") as mock_settings:
        mock_settings.return_value.credentials_encryption_key = _TEST_ENC_KEY_B64

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post(
                f"/results/{ALIAS_ID}",
                content=payload,
                headers={"X-Signature-SHA256": _hmac_sig(payload)},
            )

    # execute was called with UPDATE ... SET status = $1 ...
    mock_conn.execute.assert_called_once()
    exec_args = mock_conn.execute.call_args.args
    assert "results_received" in str(exec_args[1])  # status value


@pytest.mark.asyncio
async def test_webhook_enqueues_reidentify_job_with_correct_fields(app, mock_conn, mock_minio, mock_redis):
    """Enqueued reidentify_job contains org_id, alias_id, result_key, is_dicom."""
    payload = b"RESULT"
    mock_conn.fetchrow.side_effect = [_study_row(), _dest_row()]
    mock_conn.execute = AsyncMock()

    with patch("app.routers.results._gateway_settings") as mock_settings:
        mock_settings.return_value.credentials_encryption_key = _TEST_ENC_KEY_B64

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            await client.post(
                f"/results/{ALIAS_ID}",
                content=payload,
                headers={"X-Signature-SHA256": _hmac_sig(payload)},
            )

    job = json.loads(mock_redis.rpush.call_args.args[1])
    assert job["org_id"] == ORG_ID
    assert job["alias_id"] == ALIAS_ID
    assert "result_key" in job
    assert isinstance(job["is_dicom"], bool)


@pytest.mark.asyncio
async def test_webhook_edge_origin_holds_for_poll_no_enqueue(app, mock_conn, mock_minio, mock_redis):
    """An edge-origin study (edge_id set) is held at ai_result_available, NOT re-identified.

    Central has no PHI vault entry for it — enqueuing reidentify would 404 and lose
    the patient's result. The edge polls and re-identifies locally instead.
    """
    payload = b"RESULT"
    mock_conn.fetchrow.side_effect = [_study_row(edge_id="edge-xyz"), _dest_row()]
    mock_conn.execute = AsyncMock()

    with patch("app.routers.results._gateway_settings") as mock_settings:
        mock_settings.return_value.credentials_encryption_key = _TEST_ENC_KEY_B64

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                f"/results/{ALIAS_ID}",
                content=payload,
                headers={"X-Signature-SHA256": _hmac_sig(payload)},
            )

    assert resp.status_code == 200
    # status advanced to ai_result_available, NOT results_received
    exec_args = mock_conn.execute.call_args.args
    assert "ai_result_available" in str(exec_args[1])
    # and NO reidentify job was enqueued
    mock_redis.rpush.assert_not_called()
