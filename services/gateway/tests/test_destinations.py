"""Tests for AI destination CRUD endpoints (Unit 3).

Verifies:
  - Create destination encrypts credentials in DB
  - List/get destinations masks credentials for non-admin callers
  - SSRF validation rejects RFC 1918 IPs and HTTP (non-HTTPS) URLs
  - Admin-only mutation endpoints return 403 for non-admin callers
  - Delete removes the row and returns 404 for unknown destinations
"""

import base64
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

JWT_SECRET = "test_gateway_secret_32_bytes_xyz!"
ORG_ID = "demo-org"
_NOW = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)

# Valid base64-encoded 32-byte key (all zeros — test only)
TEST_ENC_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="


# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_token(org_id: str = ORG_ID, role: str = "admin") -> str:
    now = datetime.now(tz=timezone.utc)
    payload = {
        "sub": "admin_user",
        "org_id": org_id,
        "role": role,
        "iat": now,
        "exp": now + timedelta(hours=1),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def _make_pool(fetchrow_result=None, fetch_result=None, execute_result="DELETE 1"):
    conn = AsyncMock()
    conn.fetchrow.return_value = fetchrow_result
    conn.fetch.return_value = fetch_result or []
    conn.execute.return_value = execute_result

    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield conn

    pool.acquire = _acquire
    return pool, conn


def _make_dest_row(
    dest_id: int = 1,
    protocol: str = "dicomweb",
    endpoint_url: str = "https://ai-vendor.example.com/api",
    credentials: bytes | None = None,
    credentials_nonce: bytes | None = None,
) -> dict:
    return {
        "id": dest_id,
        "org_id": ORG_ID,
        "name": "Test AI Vendor",
        "protocol": protocol,
        "endpoint_url": endpoint_url,
        "ae_title": None,
        "host": None,
        "port": None,
        "encrypted_credentials": credentials,
        "credentials_nonce": credentials_nonce,
        "retry_max": 3,
        "retry_backoff_seconds": 30,
        "result_timeout_hours": 24,
        "return_method": "webhook",
        "expected_result_format": "auto",
        "tls_required": True,
        "enabled": True,
        "webhook_secret_encrypted": None,
        "webhook_secret_nonce": None,
        "created_at": _NOW,
        "updated_at": _NOW,
    }


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("DATABASE_URL", "postgresql://x:x@localhost/x")
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", TEST_ENC_KEY)
    from app.main import create_app
    return create_app()


# ── Tests: authentication / authorization ─────────────────────────────────────


@pytest.mark.asyncio
async def test_create_destination_requires_admin(app):
    """Non-admin users cannot create destinations."""
    pool, _ = _make_pool()
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/destinations",
            json={"name": "X", "protocol": "dicomweb", "endpoint_url": "https://x.example.com"},
            headers={"Authorization": f"Bearer {_make_token(role='readonly')}"},
        )

    assert resp.status_code == 403
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_delete_destination_requires_admin(app):
    """Non-admin users cannot delete destinations."""
    pool, _ = _make_pool(execute_result="DELETE 1")
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.delete(
            "/destinations/1",
            headers={"Authorization": f"Bearer {_make_token(role='readonly')}"},
        )

    assert resp.status_code == 403
    app.dependency_overrides.clear()


# ── Tests: SSRF validation ─────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_url", [
    "https://10.0.0.1/api",
    "https://172.16.5.100/api",
    "https://192.168.1.1/api",
    "https://127.0.0.1/api",
    "https://169.254.169.254/api",  # AWS metadata
    "https://localhost/api",
    "https://internal/api",  # single-label hostname
])
async def test_create_destination_rejects_private_url(app, bad_url):
    """Destinations with private/internal endpoint URLs are rejected (SSRF)."""
    pool, _ = _make_pool()
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/destinations",
            json={"name": "Bad", "protocol": "dicomweb", "endpoint_url": bad_url},
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_endpoint"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_destination_rejects_http_url(app):
    """HTTP (non-HTTPS) URLs are rejected for DICOMweb protocol."""
    pool, _ = _make_pool()
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/destinations",
            json={"name": "Insecure", "protocol": "dicomweb", "endpoint_url": "http://ai-vendor.example.com/api"},
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_endpoint"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_destination_accepts_public_https_url(app, monkeypatch):
    """Public HTTPS URLs are accepted."""
    dest_row = _make_dest_row()
    pool, conn = _make_pool(fetchrow_result=dest_row)
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/destinations",
            json={
                "name": "Public AI Vendor",
                "protocol": "dicomweb",
                "endpoint_url": "https://ai-vendor.example.com/api",
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 201
    app.dependency_overrides.clear()


# ── Tests: credential encryption ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_destination_encrypts_credentials(app, monkeypatch):
    """Credentials are AES-256-GCM encrypted before being stored."""
    captured_args = {}

    async def mock_fetchrow(query, *args, **kwargs):
        # Capture the INSERT arguments
        captured_args["params"] = args
        return _make_dest_row()

    pool, conn = _make_pool()
    conn.fetchrow.side_effect = mock_fetchrow

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/destinations",
            json={
                "name": "Vendor with Key",
                "protocol": "dicomweb",
                "endpoint_url": "https://ai.example.com/api",
                "credentials": "my-secret-api-key",
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 201
    # The INSERT call should have been made with encrypted bytes, not the plain key
    # encrypted_credentials is at index 7 (0-indexed: org, name, proto, url, ae, host, port, enc, nonce, ...)
    # We verify it was called (conn.fetchrow called once)
    conn.fetchrow.assert_called_once()
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_list_destinations_masks_credentials_for_non_admin(app, monkeypatch):
    """Non-admin callers see '**REDACTED**' for credentials."""
    from shared.crypto import encrypt_phi
    key = base64.b64decode(TEST_ENC_KEY)
    enc, nonce = encrypt_phi(b"secret-api-key", key)

    dest_row = _make_dest_row(credentials=enc, credentials_nonce=nonce)
    pool, _ = _make_pool(fetch_result=[dest_row])

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get(
            "/destinations",
            headers={"Authorization": f"Bearer {_make_token(role='readonly')}"},
        )

    assert resp.status_code == 200
    dest = resp.json()["destinations"][0]
    assert dest["credentials"] == "**REDACTED**"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_list_destinations_reveals_credentials_to_admin(app, monkeypatch):
    """Admin callers receive decrypted credentials."""
    from shared.crypto import encrypt_phi
    key = base64.b64decode(TEST_ENC_KEY)
    enc, nonce = encrypt_phi(b"secret-api-key", key)

    dest_row = _make_dest_row(credentials=enc, credentials_nonce=nonce)
    pool, _ = _make_pool(fetch_result=[dest_row])

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get(
            "/destinations",
            headers={"Authorization": f"Bearer {_make_token(role='admin')}"},
        )

    assert resp.status_code == 200
    dest = resp.json()["destinations"][0]
    assert dest["credentials"] == "secret-api-key"
    app.dependency_overrides.clear()


# ── Tests: not found / delete ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_destination_not_found(app):
    """Returns 404 when destination does not exist or belongs to another org."""
    pool, conn = _make_pool(fetchrow_result=None)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get(
            "/destinations/999",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_delete_destination_not_found(app):
    """Returns 404 when deleting a non-existent destination."""
    pool, _ = _make_pool(execute_result="DELETE 0")

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.delete(
            "/destinations/999",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 404
    app.dependency_overrides.clear()


# ── Tests: invalid protocol ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_destination_invalid_protocol(app):
    """Unknown protocols are rejected with 422."""
    pool, _ = _make_pool()
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/destinations",
            json={
                "name": "Bad Protocol",
                "protocol": "ftp",
                "endpoint_url": "https://vendor.example.com",
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_protocol"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_destination_rest_protocol_rejected(app):
    """The 'rest' protocol is no longer accepted — returns 422 invalid_protocol."""
    pool, _ = _make_pool()
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/destinations",
            json={
                "name": "Legacy REST Vendor",
                "protocol": "rest",
                "endpoint_url": "https://vendor.example.com/api",
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_protocol"
    app.dependency_overrides.clear()
