"""Tests for the Auth service JWT issuance."""

import jwt
import pytest
from fastapi.testclient import TestClient
from pwdlib import PasswordHash

_ph = PasswordHash.recommended()

ADMIN_PASSWORD = "test_admin_password_123"
READONLY_PASSWORD = "test_readonly_password_456"
JWT_SECRET = "test_secret_32_bytes_exactly_xyz!"


class _FakePool:
    """Minimal asyncpg.Pool stand-in.

    fetchrow() returns None so login falls through to the env-based fallback for
    the built-in admin/readonly accounts — no real database needed in unit tests.
    """

    async def fetchrow(self, *args, **kwargs):
        return None

    async def fetch(self, *args, **kwargs):
        return []

    async def execute(self, *args, **kwargs):
        return "OK"


@pytest.fixture
def client(monkeypatch):
    """TestClient with env vars set for two demo users and a fake DB pool."""
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("AUTH_ADMIN_PASSWORD_HASH", _ph.hash(ADMIN_PASSWORD))
    monkeypatch.setenv("AUTH_READONLY_PASSWORD_HASH", _ph.hash(READONLY_PASSWORD))
    monkeypatch.setenv("DEMO_ORG_ID", "demo-org")
    # Lazy import — module-level AuthSettings() only runs after env vars are set.
    from app.main import create_app
    from app import db

    app = create_app()
    # Override the DB pool dependency so login uses the env fallback (no real DB).
    app.dependency_overrides[db.get_pool] = lambda: _FakePool()
    return TestClient(app)


def test_admin_login_returns_token(client):
    resp = client.post(
        "/auth/token",
        data={"username": "admin", "password": ADMIN_PASSWORD},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "access_token" in body
    assert body["token_type"] == "Bearer"


def test_token_response_includes_expires_in(client):
    """Token response must include expires_in for RFC 6749 compliance."""
    resp = client.post(
        "/auth/token",
        data={"username": "admin", "password": ADMIN_PASSWORD},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "expires_in" in body
    assert isinstance(body["expires_in"], int)
    assert body["expires_in"] > 0


def test_admin_token_claims(client):
    resp = client.post(
        "/auth/token",
        data={"username": "admin", "password": ADMIN_PASSWORD},
    )
    token = resp.json()["access_token"]
    payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    assert payload["sub"] == "admin"
    assert payload["org_id"] == "demo-org"
    assert payload["role"] == "admin"
    assert "exp" in payload
    assert "iat" in payload


def test_readonly_login_returns_token(client):
    resp = client.post(
        "/auth/token",
        data={"username": "readonly", "password": READONLY_PASSWORD},
    )
    assert resp.status_code == 200
    payload = jwt.decode(resp.json()["access_token"], JWT_SECRET, algorithms=["HS256"])
    assert payload["role"] == "readonly"
    assert payload["org_id"] == "demo-org"


def test_wrong_password_returns_401(client):
    resp = client.post(
        "/auth/token",
        data={"username": "admin", "password": "wrong_password"},
    )
    assert resp.status_code == 401
    assert resp.headers["WWW-Authenticate"] == "Bearer"


def test_unknown_username_returns_401(client):
    resp = client.post(
        "/auth/token",
        data={"username": "unknown_user", "password": ADMIN_PASSWORD},
    )
    assert resp.status_code == 401


def test_missing_fields_returns_422(client):
    resp = client.post("/auth/token", data={"username": "admin"})
    assert resp.status_code == 422


def test_health_live(client):
    resp = client.get("/health/live")
    assert resp.status_code == 200


def test_empty_admin_hash_raises_at_startup(monkeypatch):
    """AuthSettings must reject empty password hashes — prevents silent auth bypass."""
    import pydantic

    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("AUTH_ADMIN_PASSWORD_HASH", "")
    monkeypatch.setenv("AUTH_READONLY_PASSWORD_HASH", _ph.hash(READONLY_PASSWORD))
    from app.config import AuthSettings

    with pytest.raises(pydantic.ValidationError, match="AUTH_ADMIN_PASSWORD_HASH"):
        AuthSettings()


def test_empty_readonly_hash_raises_at_startup(monkeypatch):
    """AuthSettings must reject empty readonly password hash."""
    import pydantic

    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("AUTH_ADMIN_PASSWORD_HASH", _ph.hash(ADMIN_PASSWORD))
    monkeypatch.setenv("AUTH_READONLY_PASSWORD_HASH", "")
    from app.config import AuthSettings

    with pytest.raises(pydantic.ValidationError, match="AUTH_READONLY_PASSWORD_HASH"):
        AuthSettings()
