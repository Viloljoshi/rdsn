"""Tests for POST /admin/demo-reset (Unit 2 + Unit 3).

All DB, Redis, and MinIO calls are mocked via FastAPI dependency_overrides.
DEMO_MODE is toggled via monkeypatch.setenv() before create_app() is called.
"""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

JWT_SECRET = "test_gateway_secret_32_bytes_xyz!"
ORG_ID = "demo-org"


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


# ── Fixtures ──────────────────────────────────────────────────────────────────


def _base_env(monkeypatch, demo_mode: str = "true") -> None:
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("FRONTEND_ORIGIN", "http://localhost:3001")
    monkeypatch.setenv("AUTH_SERVICE_URL", "http://auth:8001")
    monkeypatch.setenv("DEMO_MODE", demo_mode)
    # Clear lru_cache so fresh settings are picked up.
    from app.dependencies import _get_settings
    _get_settings.cache_clear()


def _make_pool(conn: AsyncMock) -> MagicMock:
    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield conn

    pool.acquire = _acquire
    return pool


def _good_conn() -> AsyncMock:
    conn = AsyncMock()
    conn.execute.return_value = "TRUNCATE"
    return conn


def _good_redis() -> MagicMock:
    r = MagicMock()
    r.delete.return_value = 0
    return r


def _good_minio() -> MagicMock:
    m = MagicMock()
    m.list_objects.return_value = iter([])
    m.remove_objects.return_value = iter([])
    return m


def _wire_app(app, pool=None, redis=None, minio=None):
    from app import db, minio_client, redis_client
    app.dependency_overrides[db.get_pool] = lambda: pool or _make_pool(_good_conn())
    app.dependency_overrides[redis_client.get_client] = lambda: redis or _good_redis()
    app.dependency_overrides[minio_client.get_client] = lambda: minio or _good_minio()


# ── Happy paths ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_demo_reset_returns_200_with_all_ok(monkeypatch):
    """With all stores healthy, endpoint returns 200 with all result keys = 'ok'."""
    _base_env(monkeypatch, demo_mode="true")
    from app.main import create_app
    app = create_app()
    _wire_app(app)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/admin/demo-reset",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["reset"]["redis"] == "ok"
    assert body["reset"]["db"] == "ok"
    assert body["reset"]["minio"] == "ok"


@pytest.mark.asyncio
async def test_demo_reset_deletes_all_queues(monkeypatch):
    """Redis.delete is called with all queue names from shared.queue_names."""
    _base_env(monkeypatch, demo_mode="true")
    from app.main import create_app
    app = create_app()

    mock_redis = _good_redis()
    _wire_app(app, redis=mock_redis)

    import shared.queue_names as qn
    expected_queues = {v for k, v in vars(qn).items() if not k.startswith("_") and isinstance(v, str)}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post(
            "/admin/demo-reset",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert mock_redis.delete.called
    called_with = set(mock_redis.delete.call_args[0])
    assert called_with == expected_queues


@pytest.mark.asyncio
async def test_demo_reset_truncates_studies_and_alias_mappings(monkeypatch):
    """TRUNCATE statement covers both studies and alias_mappings."""
    _base_env(monkeypatch, demo_mode="true")
    from app.main import create_app
    app = create_app()

    conn = _good_conn()
    _wire_app(app, pool=_make_pool(conn))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post(
            "/admin/demo-reset",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    sql = conn.execute.call_args[0][0]
    assert "studies" in sql.lower()
    assert "alias_mappings" in sql.lower()
    assert "truncate" in sql.lower()


@pytest.mark.asyncio
async def test_demo_reset_already_empty_stores_returns_ok(monkeypatch):
    """All stores already empty — endpoint returns 200 with all 'ok'."""
    _base_env(monkeypatch, demo_mode="true")
    from app.main import create_app
    app = create_app()

    # list_objects returns empty iterator — no remove_objects calls needed
    minio = MagicMock()
    minio.list_objects.return_value = iter([])
    minio.remove_objects.return_value = iter([])

    _wire_app(app, minio=minio)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/admin/demo-reset",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    assert resp.json()["reset"]["minio"] == "ok"


# ── Partial failure ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_demo_reset_db_failure_returns_200_partial(monkeypatch):
    """DB failure → 200 with redis/minio ok and db showing error message."""
    _base_env(monkeypatch, demo_mode="true")
    from app.main import create_app
    app = create_app()

    bad_conn = AsyncMock()
    bad_conn.execute.side_effect = Exception("pool exhausted")

    _wire_app(app, pool=_make_pool(bad_conn))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/admin/demo-reset",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["reset"]["redis"] == "ok"
    assert body["reset"]["db"].startswith("error:")
    assert body["reset"]["minio"] == "ok"


@pytest.mark.asyncio
async def test_demo_reset_all_failures_returns_500(monkeypatch):
    """When all three stores fail, endpoint returns 500."""
    _base_env(monkeypatch, demo_mode="true")
    from app.main import create_app
    app = create_app()

    bad_conn = AsyncMock()
    bad_conn.execute.side_effect = Exception("db gone")

    bad_redis = MagicMock()
    bad_redis.delete.side_effect = Exception("redis gone")

    bad_minio = MagicMock()
    bad_minio.list_objects.side_effect = Exception("minio gone")

    _wire_app(app, pool=_make_pool(bad_conn), redis=bad_redis, minio=bad_minio)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/admin/demo-reset",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 500
    body = resp.json()
    for key in ("redis", "db", "minio"):
        assert body["reset"][key].startswith("error:")


# ── Auth / guard ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_demo_reset_returns_404_when_demo_mode_false(monkeypatch):
    """DEMO_MODE=false → 404 before handler is reached."""
    _base_env(monkeypatch, demo_mode="false")
    from app.main import create_app
    app = create_app()

    # Even with a valid token + wired deps, the require_demo_mode guard fires first.
    _wire_app(app)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/admin/demo-reset",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_demo_reset_requires_bearer_token(monkeypatch):
    """DEMO_MODE=true but no token → 401."""
    _base_env(monkeypatch, demo_mode="true")
    from app.main import create_app
    app = create_app()
    _wire_app(app)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/admin/demo-reset")

    assert resp.status_code == 401
