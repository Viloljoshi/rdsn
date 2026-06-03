"""Tests for the Audit Log internal API.

asyncpg is mocked — these tests verify routing, request/response shapes,
and the append-only contract in isolation from the database.
Integration tests against a real DB are deferred to Unit 12a.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

ORG_ID = "demo-org"
UNKNOWN_ORG = "unknown-org"
_CREATED_AT = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


# ── asyncpg mock helpers ──────────────────────────────────────────────────────


class _FakeAcquireCtx:
    """Async context manager that yields a mock asyncpg connection."""

    def __init__(self, conn: AsyncMock) -> None:
        self._conn = conn

    async def __aenter__(self) -> AsyncMock:
        return self._conn

    async def __aexit__(self, *args) -> None:
        pass


@pytest.fixture
def mock_conn() -> AsyncMock:
    conn = AsyncMock()
    conn.execute = AsyncMock(return_value=None)
    conn.fetchrow = AsyncMock(return_value=None)
    conn.fetch = AsyncMock(return_value=[])
    return conn


@pytest.fixture
def mock_pool(mock_conn: AsyncMock) -> MagicMock:
    pool = MagicMock()
    pool.acquire = MagicMock(return_value=_FakeAcquireCtx(mock_conn))
    pool.close = AsyncMock()
    return pool


@pytest.fixture
def app(monkeypatch):
    import sys
    from pathlib import Path

    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost/test")

    # When running alongside other services (gateway, secure_ledger) that share
    # the `app` package name we need to:
    # 1. Prepend audit_log root so `import app` resolves here (monkeypatch
    #    reverts sys.path on teardown).
    # 2. Swap out any cached `app.*` modules for the duration of the fixture,
    #    then restore the exact pre-test state on teardown — including removing
    #    any `app.*` keys that were *added* during import (not just existing ones).
    #    monkeypatch.delitem can't do this for new keys, so we handle it manually
    #    via yield.
    audit_log_root = str(Path(__file__).parent.parent)
    monkeypatch.syspath_prepend(audit_log_root)

    # Snapshot and clear existing app.* cache
    saved = {k: sys.modules.pop(k) for k in list(sys.modules) if k == "app" or k.startswith("app.")}

    from app.main import create_app
    application = create_app()

    yield application

    # Teardown: remove any app.* modules added during this fixture (audit_log's)
    # then restore the pre-test snapshot.
    for key in list(sys.modules):
        if key == "app" or key.startswith("app."):
            del sys.modules[key]
    sys.modules.update(saved)


@pytest.fixture
async def client(app, mock_pool):
    """AsyncClient with asyncpg pool injected directly onto app.state.

    httpx's ASGITransport does not trigger ASGI lifespan events, so we
    bypass the lifespan by setting db_pool on app.state ourselves.
    """
    app.state.db_pool = mock_pool
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as c:
        yield c


# ── Helper to build a mock row dict ──────────────────────────────────────────


def _make_row(
    event_id: int = 1,
    event_type: str = "study.uploaded",
    org_id: str = ORG_ID,
    alias_id=None,
    actor: str | None = "admin",
    outcome: str = "success",
    metadata: dict | None = None,
) -> dict:
    return {
        "id": event_id,
        "event_type": event_type,
        "org_id": org_id,
        "alias_id": alias_id,
        "actor": actor,
        "outcome": outcome,
        "created_at": _CREATED_AT,
        "metadata": metadata,
    }


# ── Tests ─────────────────────────────────────────────────────────────────────


async def test_create_event_returns_201(client, mock_conn):
    """POST /internal/events with valid body returns 201 and {id, created_at}."""
    mock_conn.fetchrow.return_value = {"id": 42, "created_at": _CREATED_AT}

    response = await client.post(
        "/internal/events",
        json={
            "event_type": "study.uploaded",
            "org_id": ORG_ID,
            "alias_id": str(uuid4()),
            "actor": "admin",
            "outcome": "success",
            "metadata": {"filename": "scan.dcm"},
        },
    )

    assert response.status_code == 201
    data = response.json()
    assert data["id"] == 42
    assert "created_at" in data


async def test_create_event_with_minimal_fields(client, mock_conn):
    """POST with only required fields (event_type, org_id, outcome) returns 201."""
    mock_conn.fetchrow.return_value = {"id": 7, "created_at": _CREATED_AT}

    response = await client.post(
        "/internal/events",
        json={
            "event_type": "study.deleted",
            "org_id": ORG_ID,
            "outcome": "success",
        },
    )

    assert response.status_code == 201
    data = response.json()
    assert data["id"] == 7


async def test_list_events_returns_events(client, mock_conn):
    """GET /internal/events?org_id=demo-org returns {events, limit, offset}."""
    alias_id = uuid4()
    mock_conn.fetch.return_value = [
        _make_row(event_id=1, alias_id=alias_id),
        _make_row(event_id=2, alias_id=None, actor=None),
    ]

    response = await client.get("/internal/events", params={"org_id": ORG_ID})

    assert response.status_code == 200
    data = response.json()
    assert "events" in data
    assert len(data["events"]) == 2
    assert data["limit"] == 50
    assert data["offset"] == 0
    # alias_id present in first event
    assert data["events"][0]["alias_id"] == str(alias_id)
    # alias_id absent in second event
    assert data["events"][1]["alias_id"] is None


async def test_list_events_empty_for_unknown_org(client, mock_conn):
    """GET with an unknown org_id returns an empty events list."""
    mock_conn.fetch.return_value = []

    response = await client.get("/internal/events", params={"org_id": UNKNOWN_ORG})

    assert response.status_code == 200
    data = response.json()
    assert data["events"] == []


async def test_create_event_invalid_alias_id_returns_422(client, mock_conn):
    """POST with an alias_id that is not a valid UUID returns 422."""
    response = await client.post(
        "/internal/events",
        json={
            "event_type": "study.uploaded",
            "org_id": ORG_ID,
            "alias_id": "not-a-uuid",
            "outcome": "success",
        },
    )

    assert response.status_code == 422
    # DB must not be hit
    mock_conn.fetchrow.assert_not_awaited()


async def test_no_delete_endpoint_returns_405(client):
    """DELETE /internal/events is not defined — returns 405 Method Not Allowed."""
    response = await client.delete("/internal/events")
    assert response.status_code == 405


async def test_health_live_returns_200(client):
    """GET /health/live returns 200 without hitting the DB."""
    response = await client.get("/health/live")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == "audit-log"


async def test_pagination_limit_offset(client, mock_conn):
    """Limit and offset query params are reflected in the response."""
    mock_conn.fetch.return_value = []

    response = await client.get(
        "/internal/events",
        params={"org_id": ORG_ID, "limit": 10, "offset": 20},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["limit"] == 10
    assert data["offset"] == 20


# ── /internal/events/incidents tests ─────────────────────────────────────────────────


async def test_incidents_returns_empty_list(client, mock_conn):
    """GET /internal/events/incidents with no events → 200 with empty list."""
    mock_conn.fetch.return_value = []

    response = await client.get("/internal/events/incidents", params={"org_id": ORG_ID})

    assert response.status_code == 200
    data = response.json()
    assert data["events"] == []
    assert "event_types" in data
    assert "limit" in data


async def test_incidents_returns_incident_events(client, mock_conn):
    """GET /internal/events/incidents returns validation_failed events."""
    alias_id = uuid4()
    mock_conn.fetch.return_value = [
        _make_row(
            event_id=5,
            event_type="validation_failed",
            alias_id=alias_id,
            outcome="failure",
        )
    ]

    response = await client.get("/internal/events/incidents", params={"org_id": ORG_ID})

    assert response.status_code == 200
    data = response.json()
    assert len(data["events"]) == 1
    assert data["events"][0]["event_type"] == "validation_failed"
    assert data["events"][0]["outcome"] == "failure"


async def test_incidents_filters_by_event_type(client, mock_conn):
    """event_types param restricts which incident types are returned."""
    mock_conn.fetch.return_value = []

    response = await client.get(
        "/internal/events/incidents",
        params={"org_id": ORG_ID, "event_types": "validation_failed"},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["event_types"] == ["validation_failed"]


async def test_incidents_rejects_unknown_event_type(client, mock_conn):
    """Unknown event type in filter → 422."""
    response = await client.get(
        "/internal/events/incidents",
        params={"org_id": ORG_ID, "event_types": "not_a_real_type"},
    )

    assert response.status_code == 422


async def test_incidents_default_types_are_all_incident_types(client, mock_conn):
    """Without event_types param, all incident types are included."""
    mock_conn.fetch.return_value = []

    response = await client.get("/internal/events/incidents", params={"org_id": ORG_ID})

    assert response.status_code == 200
    data = response.json()
    resolved = set(data["event_types"])
    assert "auth_failed" in resolved
    assert "forwarding_failed" in resolved
    assert "validation_failed" in resolved


async def test_incidents_pagination(client, mock_conn):
    """limit and offset are reflected in the incidents response."""
    mock_conn.fetch.return_value = []

    response = await client.get(
        "/internal/events/incidents",
        params={"org_id": ORG_ID, "limit": 5, "offset": 10},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["limit"] == 5
    assert data["offset"] == 10


async def test_incidents_requires_org_id(client, mock_conn):
    """GET /internal/events/incidents without org_id → 422."""
    response = await client.get("/internal/events/incidents")
    assert response.status_code == 422
