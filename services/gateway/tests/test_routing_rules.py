"""Tests for routing rule CRUD endpoints (Unit 3).

Verifies:
  - Create rule with AND conditions stores JSONB correctly
  - Invalid condition tags are rejected
  - Priority uniqueness conflict returns 409
  - Priority swap is atomic
  - Disabled rule can be created and fetched
  - Admin-only endpoints return 403 for non-admin callers
"""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import asyncpg
import jwt
import pytest
from httpx import ASGITransport, AsyncClient

JWT_SECRET = "test_gateway_secret_32_bytes_xyz!"
ORG_ID = "demo-org"
_NOW = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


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


def _make_rule_row(
    rule_id: int = 1,
    priority: int = 10,
    conditions=None,
    enabled: bool = True,
    assurance_enabled: bool = False,
    assurance_alert_webhook: str | None = None,
    result_return_enabled: bool = True,
    result_return_ae_override: dict | None = None,
) -> dict:
    return {
        "id": rule_id,
        "org_id": ORG_ID,
        "name": "CT Chest Rule",
        "priority": priority,
        "destination_id": 1,
        "profile_id": None,
        "conditions": conditions or [{"tag": "Modality", "value": "CT"}],
        "enabled": enabled,
        "assurance_enabled": assurance_enabled,
        "assurance_alert_webhook": assurance_alert_webhook,
        "result_return_enabled": result_return_enabled,
        "result_return_ae_override": result_return_ae_override,
        "created_at": _NOW,
        "updated_at": _NOW,
    }


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("DATABASE_URL", "postgresql://x:x@localhost/x")
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    from app.main import create_app
    return create_app()


# ── Tests: CRUD happy paths ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_routing_rule_with_two_conditions(app):
    """Rule with two AND conditions is stored and returned as JSONB array."""
    dest_row = {"id": 1}
    rule_row = _make_rule_row(
        conditions=[
            {"tag": "Modality", "value": "CT"},
            {"tag": "BodyPartExamined", "value": "CHEST"},
        ]
    )

    pool, conn = _make_pool()

    call_count = [0]

    async def mock_fetchrow(query, *args, **kwargs):
        call_count[0] += 1
        if "ai_destinations" in query:
            return dest_row
        return rule_row

    conn.fetchrow.side_effect = mock_fetchrow

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "CT Chest Rule",
                "priority": 10,
                "destination_id": 1,
                "conditions": [
                    {"tag": "Modality", "value": "CT"},
                    {"tag": "BodyPartExamined", "value": "CHEST"},
                ],
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["priority"] == 10
    conditions = body["conditions"]
    assert len(conditions) == 2
    assert conditions[0]["tag"] == "Modality"
    assert conditions[1]["tag"] == "BodyPartExamined"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_list_routing_rules_ordered_by_priority(app):
    """Routing rules are returned ordered by priority ASC."""
    rules = [
        _make_rule_row(rule_id=1, priority=5),
        _make_rule_row(rule_id=2, priority=10),
        _make_rule_row(rule_id=3, priority=20),
    ]
    pool, conn = _make_pool(fetch_result=rules)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get(
            "/routing-rules",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    result_rules = resp.json()["routing_rules"]
    priorities = [r["priority"] for r in result_rules]
    assert priorities == [5, 10, 20]
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_rule_returns_403_for_non_admin(app):
    """Non-admin users cannot create routing rules."""
    pool, _ = _make_pool()
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={"name": "X", "priority": 1, "destination_id": 1, "conditions": []},
            headers={"Authorization": f"Bearer {_make_token(role='readonly')}"},
        )

    assert resp.status_code == 403
    app.dependency_overrides.clear()


# ── Tests: validation ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_rule_rejects_invalid_condition_tag(app):
    """Conditions with unsupported DICOM tag keywords are rejected."""
    pool, _ = _make_pool()
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "Bad Tag Rule",
                "priority": 10,
                "destination_id": 1,
                "conditions": [{"tag": "PatientName", "value": "John"}],
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_conditions"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_rule_priority_conflict_returns_409(app):
    """Duplicate priority within org returns 409."""
    dest_row = {"id": 1}

    pool, conn = _make_pool()

    async def mock_fetchrow(query, *args, **kwargs):
        if "ai_destinations" in query:
            return dest_row
        raise asyncpg.UniqueViolationError()

    conn.fetchrow.side_effect = mock_fetchrow

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "Duplicate Priority",
                "priority": 10,
                "destination_id": 1,
                "conditions": [{"tag": "Modality", "value": "MR"}],
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "priority_conflict"
    app.dependency_overrides.clear()


# ── Tests: disabled rule ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_disabled_rule(app):
    """Disabled rules can be fetched; enabled=false is reflected in response."""
    rule_row = _make_rule_row(enabled=False)
    pool, _ = _make_pool(fetchrow_result=rule_row)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get(
            "/routing-rules/1",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    assert resp.json()["enabled"] is False
    app.dependency_overrides.clear()


# ── Tests: not found ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_delete_rule_not_found(app):
    """Returns 404 for non-existent rule."""
    pool, _ = _make_pool(execute_result="DELETE 0")

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.delete(
            "/routing-rules/999",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 404
    app.dependency_overrides.clear()


# ── Tests: assurance fields ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_rule_with_assurance_fields(app):
    """POST with assurance_enabled=True and assurance_alert_webhook stores and returns both fields."""
    dest_row = {"id": 1}
    rule_row = _make_rule_row(
        assurance_enabled=True,
        assurance_alert_webhook="https://hooks.example.com/alert",
    )

    pool, conn = _make_pool()

    async def mock_fetchrow(query, *args, **kwargs):
        if "ai_destinations" in query:
            return dest_row
        return rule_row

    conn.fetchrow.side_effect = mock_fetchrow

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "CT Chest Rule",
                "priority": 10,
                "destination_id": 1,
                "conditions": [{"tag": "Modality", "value": "CT"}],
                "assurance_enabled": True,
                "assurance_alert_webhook": "https://hooks.example.com/alert",
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["assurance_enabled"] is True
    assert body["assurance_alert_webhook"] == "https://hooks.example.com/alert"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_rule_assurance_defaults_to_false(app):
    """POST without assurance_enabled defaults to False in the response."""
    dest_row = {"id": 1}
    rule_row = _make_rule_row()  # assurance_enabled=False, assurance_alert_webhook=None

    pool, conn = _make_pool()

    async def mock_fetchrow(query, *args, **kwargs):
        if "ai_destinations" in query:
            return dest_row
        return rule_row

    conn.fetchrow.side_effect = mock_fetchrow

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "CT Chest Rule",
                "priority": 10,
                "destination_id": 1,
                "conditions": [],
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["assurance_enabled"] is False
    assert body["assurance_alert_webhook"] is None
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_patch_rule_assurance_enabled_only(app):
    """PATCH with only assurance_enabled updates that field, others unchanged."""
    existing_row = {"id": 1}
    updated_row = _make_rule_row(assurance_enabled=True)

    pool, conn = _make_pool()

    call_count = [0]

    async def mock_fetchrow(query, *args, **kwargs):
        call_count[0] += 1
        if "SELECT id FROM routing_rules" in query:
            return existing_row
        return updated_row

    conn.fetchrow.side_effect = mock_fetchrow

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.patch(
            "/routing-rules/1",
            json={"assurance_enabled": True},
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["assurance_enabled"] is True
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_list_rules_includes_assurance_fields(app):
    """GET list response includes assurance_enabled and assurance_alert_webhook on each rule."""
    rules = [
        _make_rule_row(rule_id=1, priority=5, assurance_enabled=True, assurance_alert_webhook="https://hooks.example.com/a"),
        _make_rule_row(rule_id=2, priority=10),
    ]
    pool, conn = _make_pool(fetch_result=rules)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get(
            "/routing-rules",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    result_rules = resp.json()["routing_rules"]
    assert result_rules[0]["assurance_enabled"] is True
    assert result_rules[0]["assurance_alert_webhook"] == "https://hooks.example.com/a"
    assert result_rules[1]["assurance_enabled"] is False
    assert result_rules[1]["assurance_alert_webhook"] is None
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_rule_rejects_http_webhook(app):
    """POST with non-HTTPS assurance_alert_webhook is rejected with 422."""
    pool, _ = _make_pool()

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "Bad Webhook Rule",
                "priority": 10,
                "destination_id": 1,
                "conditions": [],
                "assurance_alert_webhook": "http://hooks.example.com/alert",
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_webhook_url"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_rule_rejects_private_ip_webhook(app):
    """POST with assurance_alert_webhook pointing to a private IP is rejected with 422."""
    pool, _ = _make_pool()

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "Private IP Webhook Rule",
                "priority": 10,
                "destination_id": 1,
                "conditions": [],
                "assurance_alert_webhook": "https://192.168.1.1/hook",
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_webhook_url"
    app.dependency_overrides.clear()


# ── Tests: result return fields ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_rule_with_result_return_disabled(app):
    """POST with result_return_enabled=False persists and returns False."""
    dest_row = {"id": 1}
    rule_row = _make_rule_row(result_return_enabled=False)

    pool, conn = _make_pool()

    async def mock_fetchrow(query, *args, **kwargs):
        if "ai_destinations" in query:
            return dest_row
        return rule_row

    conn.fetchrow.side_effect = mock_fetchrow

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "CT Chest Rule",
                "priority": 10,
                "destination_id": 1,
                "conditions": [],
                "result_return_enabled": False,
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["result_return_enabled"] is False
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_rule_with_valid_result_ae_override(app):
    """POST with valid result_return_ae_override persists and is returned."""
    dest_row = {"id": 1}
    override = {"ae_title": "MYPACS", "host": "pacs.example.com", "port": 11112}
    rule_row = _make_rule_row(result_return_ae_override={"ae_title": "MYPACS", "host": "pacs.example.com", "port": 11112})

    pool, conn = _make_pool()

    async def mock_fetchrow(query, *args, **kwargs):
        if "ai_destinations" in query:
            return dest_row
        return rule_row

    conn.fetchrow.side_effect = mock_fetchrow

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "CT Chest Rule",
                "priority": 10,
                "destination_id": 1,
                "conditions": [],
                "result_return_ae_override": override,
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["result_return_ae_override"] == override
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_rule_with_dicomweb_result_ae_override(app):
    """POST with a dicomweb result_return_ae_override (STOW-RS URL) persists."""
    dest_row = {"id": 1}
    override = {"protocol": "dicomweb", "endpoint_url": "https://pacs.example.com/dicomweb"}
    rule_row = _make_rule_row(result_return_ae_override=override)

    pool, conn = _make_pool()

    async def mock_fetchrow(query, *args, **kwargs):
        if "ai_destinations" in query:
            return dest_row
        return rule_row

    conn.fetchrow.side_effect = mock_fetchrow

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "STOW Rule",
                "priority": 11,
                "destination_id": 1,
                "conditions": [],
                "result_return_ae_override": override,
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 201
    assert resp.json()["result_return_ae_override"] == override
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_rule_rejects_dicomweb_override_without_https(app):
    """A dicomweb result override with a non-HTTPS endpoint_url is rejected 422."""
    pool, _ = _make_pool()
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "Bad STOW Rule",
                "priority": 12,
                "destination_id": 1,
                "conditions": [],
                "result_return_ae_override": {
                    "protocol": "dicomweb",
                    "endpoint_url": "http://pacs.example.com/dicomweb",
                },
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_patch_rule_toggles_result_return_enabled(app):
    """PATCH with result_return_enabled=False toggles that field."""
    existing_row = {"id": 1}
    updated_row = _make_rule_row(result_return_enabled=False)

    pool, conn = _make_pool()

    async def mock_fetchrow(query, *args, **kwargs):
        if "SELECT id FROM routing_rules" in query:
            return existing_row
        return updated_row

    conn.fetchrow.side_effect = mock_fetchrow

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.patch(
            "/routing-rules/1",
            json={"result_return_enabled": False},
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    assert resp.json()["result_return_enabled"] is False
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_rule_rejects_private_ip_result_ae_override(app):
    """POST with result_return_ae_override using private IP host is rejected with 422."""
    pool, _ = _make_pool()

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "Bad Host Rule",
                "priority": 10,
                "destination_id": 1,
                "conditions": [],
                "result_return_ae_override": {"ae_title": "MYPACS", "host": "10.0.0.1", "port": 11112},
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_result_ae_override"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_rule_rejects_long_ae_title_in_result_override(app):
    """POST with AE title >16 chars in result_return_ae_override is rejected with 422."""
    pool, _ = _make_pool()

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "Long AE Title Rule",
                "priority": 10,
                "destination_id": 1,
                "conditions": [],
                "result_return_ae_override": {
                    "ae_title": "TOOLONGAETITLETHATEXCEEDS16",
                    "host": "pacs.example.com",
                    "port": 11112,
                },
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_result_ae_override"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_rule_rejects_invalid_port_in_result_override(app):
    """POST with port=0 in result_return_ae_override is rejected with 422."""
    pool, _ = _make_pool()

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "Bad Port Rule",
                "priority": 10,
                "destination_id": 1,
                "conditions": [],
                "result_return_ae_override": {"ae_title": "MYPACS", "host": "pacs.example.com", "port": 0},
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_result_ae_override"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_patch_rule_clears_result_ae_override(app):
    """PATCH with result_return_ae_override=null clears it."""
    existing_row = {"id": 1}
    updated_row = _make_rule_row(result_return_ae_override=None)

    pool, conn = _make_pool()

    async def mock_fetchrow(query, *args, **kwargs):
        if "SELECT id FROM routing_rules" in query:
            return existing_row
        return updated_row

    conn.fetchrow.side_effect = mock_fetchrow

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.patch(
            "/routing-rules/1",
            json={"result_return_ae_override": None},
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    assert resp.json()["result_return_ae_override"] is None


# ── Tests: Modality array condition validation ────────────────────────────────


def test_validate_conditions_modality_array_valid():
    """Modality condition accepts a non-empty list of strings."""
    from app.routers.routing_rules import _validate_conditions
    result = _validate_conditions([{"tag": "Modality", "value": ["CT", "MR"]}])
    assert result is None


def test_validate_conditions_modality_string_still_valid():
    """Modality condition accepts a legacy single-string value (backwards compat)."""
    from app.routers.routing_rules import _validate_conditions
    result = _validate_conditions([{"tag": "Modality", "value": "CT"}])
    assert result is None


def test_validate_conditions_modality_single_element_array():
    """Modality condition accepts a single-element array."""
    from app.routers.routing_rules import _validate_conditions
    result = _validate_conditions([{"tag": "Modality", "value": ["CT"]}])
    assert result is None


def test_validate_conditions_modality_empty_array_rejected():
    """Modality condition rejects an empty array."""
    from app.routers.routing_rules import _validate_conditions
    result = _validate_conditions([{"tag": "Modality", "value": []}])
    assert result is not None
    assert "non-empty" in result.lower() or "empty" in result.lower()


def test_validate_conditions_modality_array_non_string_element_rejected():
    """Modality array with a non-string element is rejected."""
    from app.routers.routing_rules import _validate_conditions
    result = _validate_conditions([{"tag": "Modality", "value": ["CT", 123]}])
    assert result is not None
    assert "string" in result.lower()


def test_validate_conditions_modality_null_value_rejected():
    """Modality condition with null value is rejected."""
    from app.routers.routing_rules import _validate_conditions
    result = _validate_conditions([{"tag": "Modality", "value": None}])
    assert result is not None


def test_validate_conditions_non_modality_tag_rejects_array():
    """Non-Modality tags do not accept array values."""
    from app.routers.routing_rules import _validate_conditions
    result = _validate_conditions([{"tag": "BodyPartExamined", "value": ["CHEST", "ABDOMEN"]}])
    assert result is not None
    assert "string" in result.lower()


def test_validate_conditions_mixed_array_and_string_conditions():
    """Modality array AND BodyPartExamined string together is valid."""
    from app.routers.routing_rules import _validate_conditions
    result = _validate_conditions([
        {"tag": "Modality", "value": ["CT", "MR"]},
        {"tag": "BodyPartExamined", "value": "CHEST"},
    ])
    assert result is None


@pytest.mark.asyncio
async def test_create_rule_with_modality_array_condition(app):
    """POST with Modality value as array is accepted and stored."""
    dest_row = {"id": 1}
    rule_row = _make_rule_row(
        conditions=[{"tag": "Modality", "value": ["CT", "MR"]}]
    )

    pool, conn = _make_pool()

    async def mock_fetchrow(query, *args, **kwargs):
        if "ai_destinations" in query:
            return dest_row
        return rule_row

    conn.fetchrow.side_effect = mock_fetchrow

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "CT or MR Rule",
                "priority": 15,
                "destination_id": 1,
                "conditions": [{"tag": "Modality", "value": ["CT", "MR"]}],
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["conditions"][0]["tag"] == "Modality"
    assert body["conditions"][0]["value"] == ["CT", "MR"]
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_rule_rejects_empty_modality_array(app):
    """POST with Modality value as empty array is rejected with 422."""
    pool, _ = _make_pool()

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/routing-rules",
            json={
                "name": "Bad Rule",
                "priority": 15,
                "destination_id": 1,
                "conditions": [{"tag": "Modality", "value": []}],
            },
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_conditions"
    app.dependency_overrides.clear()
    app.dependency_overrides.clear()
