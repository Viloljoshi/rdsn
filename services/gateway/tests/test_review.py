"""Tests for /review endpoints — PHI-flagged study review workflow (Unit 6)."""

import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

JWT_SECRET = "test_gateway_secret_32_bytes_xyz!"
ORG_ID = "demo-org"
ALIAS_ID = "550e8400-e29b-41d4-a716-446655440000"
DEST_ID = 42
_NOW = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


# ── Helpers ───────────────────────────────────────────────────────────────────


def _make_token(role: str = "admin") -> str:
    now = datetime.now(tz=timezone.utc)
    payload = {
        "sub": "admin_user",
        "org_id": ORG_ID,
        "role": role,
        "iat": now,
        "exp": now + timedelta(hours=1),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def _make_conn(**kwargs) -> AsyncMock:
    conn = AsyncMock()
    for attr, value in kwargs.items():
        setattr(conn, attr, value)
    return conn


def _make_pool(conn: AsyncMock) -> MagicMock:
    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield conn

    pool.acquire = _acquire
    return pool


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("FRONTEND_ORIGIN", "http://localhost:3001")
    monkeypatch.setenv("AUTH_SERVICE_URL", "http://auth:8001")
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    from app.main import create_app
    return create_app()


def _study_row(status: str = "pending_review", dest_id: int | None = DEST_ID) -> dict:
    return {
        "alias_id": ALIAS_ID,
        "matched_destination_id": dest_id,
        "status": status,
    }


# ── GET /review — list pending studies ───────────────────────────────────────


@pytest.mark.asyncio
async def test_list_pending_review_returns_empty_list(app):
    """No pending studies → 200 with empty list."""
    conn = AsyncMock()
    conn.fetch.return_value = []
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: _make_pool(conn)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get(
            "/review",
            headers={"Authorization": f"Bearer {_make_token(role='readonly')}"},
        )

    assert resp.status_code == 200
    assert resp.json() == {"studies": []}
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_list_pending_review_returns_studies_with_metadata(app):
    """Pending studies list includes rule_name and destination_name."""
    conn = AsyncMock()
    conn.fetch.return_value = [
        {
            "alias_id": ALIAS_ID,
            "modality": "US",
            "study_description": "Abdominal US",
            "rule_name": "US Rule",
            "destination_name": "AI Vendor",
            "updated_at": _NOW,
        }
    ]
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: _make_pool(conn)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get(
            "/review",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert len(data["studies"]) == 1
    study = data["studies"][0]
    assert study["alias_id"] == ALIAS_ID
    assert study["modality"] == "US"
    assert study["rule_name"] == "US Rule"
    assert study["destination_name"] == "AI Vendor"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_list_pending_review_requires_authentication(app):
    """No token → 401."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get("/review")

    assert resp.status_code == 401


# ── POST /review/{alias_id}/approve ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_approve_transitions_to_forwarding_and_enqueues_job(app):
    """Approve pending study → 200, status forwarding, forward_job enqueued."""
    conn = AsyncMock()
    conn.fetchrow.return_value = _study_row()
    conn.execute.return_value = "UPDATE 1"

    mock_redis = MagicMock()

    from app import db, redis_client
    app.dependency_overrides[db.get_pool] = lambda: _make_pool(conn)
    app.dependency_overrides[redis_client.get_client] = lambda: mock_redis

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            f"/review/{ALIAS_ID}/approve",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    assert resp.json() == {"status": "forwarding"}
    mock_redis.rpush.assert_called_once()
    job = json.loads(mock_redis.rpush.call_args.args[1])
    assert job["alias_id"] == ALIAS_ID
    assert job["org_id"] == ORG_ID
    assert job["destination_id"] == DEST_ID
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_approve_requires_admin_role(app):
    """Readonly user cannot approve — 403."""
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: _make_pool(AsyncMock())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            f"/review/{ALIAS_ID}/approve",
            headers={"Authorization": f"Bearer {_make_token(role='readonly')}"},
        )

    assert resp.status_code == 403
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_approve_returns_404_for_unknown_alias_id(app):
    """Unknown alias_id → 404."""
    conn = AsyncMock()
    conn.fetchrow.return_value = None

    from app import db, redis_client
    app.dependency_overrides[db.get_pool] = lambda: _make_pool(conn)
    app.dependency_overrides[redis_client.get_client] = lambda: MagicMock()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            f"/review/{ALIAS_ID}/approve",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_approve_returns_409_when_not_pending_review(app):
    """Study not in pending_review → 409."""
    conn = AsyncMock()
    conn.fetchrow.return_value = _study_row(status="forwarding")

    from app import db, redis_client
    app.dependency_overrides[db.get_pool] = lambda: _make_pool(conn)
    app.dependency_overrides[redis_client.get_client] = lambda: MagicMock()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            f"/review/{ALIAS_ID}/approve",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "not_pending_review"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_approve_returns_409_when_no_matched_destination(app):
    """Study with no matched_destination_id cannot be approved."""
    conn = AsyncMock()
    conn.fetchrow.return_value = _study_row(dest_id=None)

    from app import db, redis_client
    app.dependency_overrides[db.get_pool] = lambda: _make_pool(conn)
    app.dependency_overrides[redis_client.get_client] = lambda: MagicMock()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            f"/review/{ALIAS_ID}/approve",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "no_destination"
    app.dependency_overrides.clear()


# ── POST /review/{alias_id}/reject ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_reject_transitions_to_blocked(app):
    """Reject pending study → 200, status blocked."""
    conn = AsyncMock()
    conn.fetchrow.return_value = {"status": "pending_review"}
    conn.execute.return_value = "UPDATE 1"

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: _make_pool(conn)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            f"/review/{ALIAS_ID}/reject",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    assert resp.json() == {"status": "blocked"}
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_reject_requires_admin_role(app):
    """Readonly user cannot reject — 403."""
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: _make_pool(AsyncMock())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            f"/review/{ALIAS_ID}/reject",
            headers={"Authorization": f"Bearer {_make_token(role='readonly')}"},
        )

    assert resp.status_code == 403
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_reject_returns_404_for_unknown_alias_id(app):
    """Unknown alias_id → 404."""
    conn = AsyncMock()
    conn.fetchrow.return_value = None

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: _make_pool(conn)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            f"/review/{ALIAS_ID}/reject",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_reject_returns_409_when_not_pending_review(app):
    """Study not in pending_review → 409."""
    conn = AsyncMock()
    conn.fetchrow.return_value = {"status": "blocked"}

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: _make_pool(conn)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            f"/review/{ALIAS_ID}/reject",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "not_pending_review"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_reject_does_not_enqueue_forward_job(app):
    """Reject must not enqueue a forward_job."""
    conn = AsyncMock()
    conn.fetchrow.return_value = {"status": "pending_review"}
    conn.execute.return_value = "UPDATE 1"

    mock_redis = MagicMock()

    from app import db, redis_client
    app.dependency_overrides[db.get_pool] = lambda: _make_pool(conn)
    app.dependency_overrides[redis_client.get_client] = lambda: mock_redis

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        await ac.post(
            f"/review/{ALIAS_ID}/reject",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    mock_redis.rpush.assert_not_called()
    app.dependency_overrides.clear()
