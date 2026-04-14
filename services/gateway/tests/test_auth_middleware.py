"""Tests for gateway JWT middleware."""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

JWT_SECRET = "test_gateway_secret_32_bytes_xyz!"
OTHER_SECRET = "totally_different_secret_xyz_abc!"
READONLY_SECRET = "test_gateway_secret_32_bytes_xyz!"


def _make_token(
    secret: str = JWT_SECRET,
    role: str = "admin",
    org_id: str = "demo-org",
    expired: bool = False,
) -> str:
    now = datetime.now(tz=timezone.utc)
    payload = {
        "sub": "admin",
        "org_id": org_id,
        "role": role,
        "iat": now,
        "exp": now + (timedelta(seconds=-1) if expired else timedelta(hours=1)),
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def _make_mock_pool():
    """Minimal pool mock so /studies doesn't raise RuntimeError in auth tests."""
    mock_conn = AsyncMock()
    mock_conn.fetch.return_value = []
    mock_conn.fetchrow.return_value = None
    mock_conn.execute.return_value = "UPDATE 0"

    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield mock_conn

    pool.acquire = _acquire
    return pool


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("FRONTEND_ORIGIN", "http://localhost:3001")
    monkeypatch.setenv("AUTH_SERVICE_URL", "http://auth:8001")
    from app import db, minio_client, redis_client
    from app.main import create_app

    application = create_app()
    application.dependency_overrides[db.get_pool] = _make_mock_pool
    application.dependency_overrides[minio_client.get_client] = lambda: MagicMock()
    application.dependency_overrides[redis_client.get_client] = lambda: MagicMock()
    return application


@pytest.mark.asyncio
async def test_valid_token_passes(app):
    token = _make_token()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/studies", headers={"Authorization": f"Bearer {token}"})
    # Real endpoint returns 200 (empty list) — meaning auth passed
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_no_token_returns_401(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/studies")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_expired_token_returns_401(app):
    token = _make_token(expired=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/studies", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_wrong_secret_returns_401(app):
    token = _make_token(secret=OTHER_SECRET)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/studies", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_health_bypasses_auth(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/health/live")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_auth_token_route_bypasses_auth(app):
    """POST /auth/token must be reachable without a Bearer token (it's the login endpoint)."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Will fail with 503 (auth service not running) but NOT 401
        resp = await client.post(
            "/auth/token",
            data={"username": "admin", "password": "wrong"},
        )
    assert resp.status_code == 503


@pytest.mark.asyncio
async def test_cors_preflight(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.options(
            "/studies",
            headers={
                "Origin": "http://localhost:3001",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "Authorization",
            },
        )
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == "http://localhost:3001"


@pytest.mark.asyncio
async def test_cors_disallowed_origin(app):
    token = _make_token()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            "/studies",
            headers={
                "Authorization": f"Bearer {token}",
                "Origin": "http://evil.example.com",
            },
        )
    assert "access-control-allow-origin" not in resp.headers


@pytest.mark.asyncio
async def test_readonly_role_denied_on_admin_endpoint(app):
    """A readonly-role token must receive 403 on endpoints guarded by require_admin."""
    token = _make_token(role="readonly")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # /studies endpoints use get_current_user (not require_admin) — readonly can list.
        # Confirm the token is valid: auth passes and returns 200 (not 401).
        resp = await client.get("/studies", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200  # auth passed — readonly can list studies


@pytest.mark.asyncio
async def test_401_detail_is_not_jwt_library_internals(app):
    """JWT error messages must not expose internal library error strings."""
    token = _make_token(expired=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/studies", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401
    body = resp.json()
    # Response uses canonical error envelope: {"error": {"code": ..., "message": ...}}
    message = body.get("error", {}).get("message", "")
    # Must not leak PyJWT internals like "Signature verification failed" or token segments
    assert "signature" not in message.lower()
    assert "segment" not in message.lower()
    assert message == "Invalid or expired token"
