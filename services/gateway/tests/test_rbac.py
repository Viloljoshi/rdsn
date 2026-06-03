"""RBAC matrix tests for all protected gateway endpoints (Unit 7).

Verifies that:
  - Readonly users can call GET (read) endpoints → 200
  - Readonly users are blocked from POST/PATCH/DELETE (mutation) endpoints → 403
  - Admin users can call mutation endpoints → not 403 (auth passes)

These tests focus on role enforcement, not business logic. DB responses are
minimal mocks — we only need to confirm auth/role checks happen correctly.
"""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

JWT_SECRET = "test_gateway_secret_32_bytes_xyz!"
ORG_ID = "demo-org"
ALIAS_ID = "550e8400-e29b-41d4-a716-446655440000"
TEST_ENC_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="


# ── Token helpers ─────────────────────────────────────────────────────────────


def _make_token(role: str = "admin") -> str:
    now = datetime.now(tz=timezone.utc)
    payload = {
        "sub": "user",
        "org_id": ORG_ID,
        "role": role,
        "iat": now,
        "exp": now + timedelta(hours=1),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def _admin() -> str:
    return _make_token(role="admin")


def _readonly() -> str:
    return _make_token(role="readonly")


# ── App / dependency fixtures ─────────────────────────────────────────────────


def _make_pool(conn: AsyncMock) -> MagicMock:
    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield conn

    pool.acquire = _acquire
    return pool


def _permissive_conn() -> AsyncMock:
    """AsyncMock connection that returns safe defaults for any query."""
    conn = AsyncMock()
    conn.fetchrow.return_value = None
    conn.fetch.return_value = []
    conn.execute.return_value = "UPDATE 0"
    return conn


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("FRONTEND_ORIGIN", "http://localhost:3001")
    monkeypatch.setenv("AUTH_SERVICE_URL", "http://auth:8001")
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", TEST_ENC_KEY)
    from app.main import create_app
    return create_app()


@pytest.fixture
def pool_and_conn():
    conn = _permissive_conn()
    pool = _make_pool(conn)
    return pool, conn


# ── Helper: call an endpoint and return the status code ──────────────────────


async def _call(app, method: str, path: str, token: str, pool, extra_overrides: dict | None = None) -> int:
    from app import db, redis_client
    app.dependency_overrides[db.get_pool] = lambda: pool
    app.dependency_overrides[redis_client.get_client] = lambda: MagicMock()
    if extra_overrides:
        for dep, override in extra_overrides.items():
            app.dependency_overrides[dep] = override

    headers = {"Authorization": f"Bearer {token}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        fn = getattr(ac, method.lower())
        # GET and DELETE don't accept a request body
        if method.upper() in ("GET", "DELETE"):
            resp = await fn(path, headers=headers)
        else:
            resp = await fn(path, headers=headers, json={})

    app.dependency_overrides.clear()
    return resp.status_code


# ── Destinations RBAC ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_destinations_get_allows_readonly(app, pool_and_conn):
    """Readonly can list destinations."""
    pool, _ = pool_and_conn
    status = await _call(app, "GET", "/destinations", _readonly(), pool)
    assert status == 200


@pytest.mark.asyncio
async def test_destinations_post_blocks_readonly(app, pool_and_conn):
    """Readonly cannot create a destination."""
    pool, _ = pool_and_conn
    status = await _call(app, "POST", "/destinations", _readonly(), pool)
    assert status == 403


@pytest.mark.asyncio
async def test_destinations_patch_blocks_readonly(app, pool_and_conn):
    """Readonly cannot update a destination."""
    pool, _ = pool_and_conn
    status = await _call(app, "PATCH", "/destinations/1", _readonly(), pool)
    assert status == 403


@pytest.mark.asyncio
async def test_destinations_delete_blocks_readonly(app, pool_and_conn):
    """Readonly cannot delete a destination."""
    pool, _ = pool_and_conn
    status = await _call(app, "DELETE", "/destinations/1", _readonly(), pool)
    assert status == 403


@pytest.mark.asyncio
async def test_destinations_post_allows_admin(app, pool_and_conn):
    """Admin is not blocked by role check on destinations POST (may fail validation, not auth)."""
    pool, _ = pool_and_conn
    status = await _call(app, "POST", "/destinations", _admin(), pool)
    assert status != 403


# ── Routing Rules RBAC ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_routing_rules_get_allows_readonly(app, pool_and_conn):
    """Readonly can list routing rules."""
    pool, _ = pool_and_conn
    status = await _call(app, "GET", "/routing-rules", _readonly(), pool)
    assert status == 200


@pytest.mark.asyncio
async def test_routing_rules_post_blocks_readonly(app, pool_and_conn):
    """Readonly cannot create a routing rule."""
    pool, _ = pool_and_conn
    status = await _call(app, "POST", "/routing-rules", _readonly(), pool)
    assert status == 403


@pytest.mark.asyncio
async def test_routing_rules_delete_blocks_readonly(app, pool_and_conn):
    """Readonly cannot delete a routing rule."""
    pool, _ = pool_and_conn
    status = await _call(app, "DELETE", "/routing-rules/1", _readonly(), pool)
    assert status == 403


# ── Profiles RBAC ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_profiles_get_allows_readonly(app, pool_and_conn):
    """Readonly can list profiles."""
    pool, _ = pool_and_conn
    status = await _call(app, "GET", "/profiles", _readonly(), pool)
    assert status == 200


@pytest.mark.asyncio
async def test_profiles_clone_blocks_readonly(app, pool_and_conn):
    """Readonly cannot clone a profile (POST /profiles/clone/{id})."""
    pool, _ = pool_and_conn
    status = await _call(app, "POST", "/profiles/clone/1", _readonly(), pool)
    assert status == 403


@pytest.mark.asyncio
async def test_profiles_delete_blocks_readonly(app, pool_and_conn):
    """Readonly cannot delete a profile."""
    pool, _ = pool_and_conn
    status = await _call(app, "DELETE", "/profiles/1", _readonly(), pool)
    assert status == 403


# ── Review RBAC ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_review_get_allows_readonly(app, pool_and_conn):
    """Readonly can view the review queue."""
    pool, _ = pool_and_conn
    status = await _call(app, "GET", "/review", _readonly(), pool)
    assert status == 200


@pytest.mark.asyncio
async def test_review_approve_blocks_readonly(app, pool_and_conn):
    """Readonly cannot approve a review."""
    pool, _ = pool_and_conn
    status = await _call(app, "POST", f"/review/{ALIAS_ID}/approve", _readonly(), pool)
    assert status == 403


@pytest.mark.asyncio
async def test_review_reject_blocks_readonly(app, pool_and_conn):
    """Readonly cannot reject a review."""
    pool, _ = pool_and_conn
    status = await _call(app, "POST", f"/review/{ALIAS_ID}/reject", _readonly(), pool)
    assert status == 403


@pytest.mark.asyncio
async def test_review_approve_allows_admin(app, pool_and_conn):
    """Admin is not blocked by role check on review approve (may get 404/409, not 403)."""
    pool, conn = pool_and_conn
    conn.fetchrow.return_value = None  # → 404
    status = await _call(app, "POST", f"/review/{ALIAS_ID}/approve", _admin(), pool)
    assert status != 403


@pytest.mark.asyncio
async def test_review_reject_allows_admin(app, pool_and_conn):
    """Admin is not blocked by role check on review reject (may get 404, not 403)."""
    pool, conn = pool_and_conn
    conn.fetchrow.return_value = None  # → 404
    status = await _call(app, "POST", f"/review/{ALIAS_ID}/reject", _admin(), pool)
    assert status != 403


# ── Unblock RBAC ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_unblock_blocks_readonly(app, pool_and_conn):
    """Readonly cannot unblock a study — must receive 403."""
    pool, _ = pool_and_conn
    status = await _call(app, "PATCH", f"/studies/{ALIAS_ID}/unblock", _readonly(), pool)
    assert status == 403


@pytest.mark.asyncio
async def test_unblock_allows_admin(app, pool_and_conn):
    """Admin is not blocked by role check on unblock (may get 404, not 403)."""
    pool, conn = pool_and_conn
    conn.fetchrow.return_value = None  # → 404
    status = await _call(app, "PATCH", f"/studies/{ALIAS_ID}/unblock", _admin(), pool)
    assert status != 403


@pytest.mark.asyncio
async def test_unblock_unauthenticated(app, pool_and_conn):
    """Unauthenticated request to unblock → 401."""
    pool, _ = pool_and_conn
    from app import db, redis_client
    app.dependency_overrides[db.get_pool] = lambda: pool
    app.dependency_overrides[redis_client.get_client] = lambda: MagicMock()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as ac:
        resp = await ac.patch(f"/studies/{ALIAS_ID}/unblock")
    app.dependency_overrides.clear()
    assert resp.status_code == 401
