"""Tests for gateway JWT middleware."""

from datetime import datetime, timedelta, timezone

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

JWT_SECRET = "test_gateway_secret_32_bytes_xyz!"
OTHER_SECRET = "totally_different_secret_xyz_abc!"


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


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("FRONTEND_ORIGIN", "http://localhost:3001")
    monkeypatch.setenv("AUTH_SERVICE_URL", "http://auth:8001")
    from app.main import create_app

    return create_app()


@pytest.mark.asyncio
async def test_valid_token_passes(app):
    token = _make_token()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/studies", headers={"Authorization": f"Bearer {token}"})
    # Stub returns 501, not 401 — meaning auth passed
    assert resp.status_code == 501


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
    assert resp.status_code != 401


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
    assert "access-control-allow-origin" in resp.headers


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
