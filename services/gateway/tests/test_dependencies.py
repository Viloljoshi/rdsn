"""Tests for gateway dependency providers — Unit 1 (require_demo_mode).

Verifies that:
  - require_demo_mode raises 404 when demo_mode=False (default)
  - require_demo_mode raises 404 when DEMO_MODE env var is absent
  - require_demo_mode passes through when demo_mode=True
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import jwt
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

JWT_SECRET = "test_gateway_secret_32_bytes_xyz!"


def _make_token(role: str = "admin") -> str:
    now = datetime.now(tz=timezone.utc)
    payload = {
        "sub": "user",
        "org_id": "demo-org",
        "role": role,
        "iat": now,
        "exp": now + timedelta(hours=1),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def _make_app(demo_mode_env: str | None, monkeypatch) -> FastAPI:
    """Create a minimal gateway app with the given DEMO_MODE env setting."""
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("FRONTEND_ORIGIN", "http://localhost:3001")
    monkeypatch.setenv("AUTH_SERVICE_URL", "http://auth:8001")
    if demo_mode_env is not None:
        monkeypatch.setenv("DEMO_MODE", demo_mode_env)
    else:
        monkeypatch.delenv("DEMO_MODE", raising=False)

    # Clear the lru_cache so fresh settings are read from env.
    from app.dependencies import _get_settings
    _get_settings.cache_clear()

    from app.main import create_app
    return create_app()


@pytest.mark.asyncio
async def test_require_demo_mode_returns_404_when_flag_is_false(monkeypatch):
    """With DEMO_MODE=false, POST /admin/demo-reset returns 404."""
    app = _make_app("false", monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/admin/demo-reset",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_require_demo_mode_returns_404_when_env_absent(monkeypatch):
    """With DEMO_MODE env var unset, POST /admin/demo-reset returns 404."""
    app = _make_app(None, monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/admin/demo-reset",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_require_demo_mode_passes_through_when_flag_is_true(monkeypatch):
    """With DEMO_MODE=true the route handler is reached (not blocked by dependency)."""
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    app = _make_app("true", monkeypatch)

    # Override infra deps so the handler doesn't blow up without real services.
    mock_conn = AsyncMock()
    mock_conn.execute.return_value = "TRUNCATE"
    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield mock_conn

    pool.acquire = _acquire

    mock_redis = MagicMock()
    mock_redis.delete.return_value = 0

    mock_minio = MagicMock()
    mock_minio.list_objects.return_value = iter([])

    from app import db, minio_client, redis_client
    app.dependency_overrides[db.get_pool] = lambda: pool
    app.dependency_overrides[redis_client.get_client] = lambda: mock_redis
    app.dependency_overrides[minio_client.get_client] = lambda: mock_minio

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/admin/demo-reset",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )
    # 200 means the route handler ran (dependency didn't 404)
    assert resp.status_code == 200
    body = resp.json()
    assert "reset" in body
