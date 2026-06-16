"""Tests for anonymization profile CRUD endpoints (Unit 3).

Verifies:
  - List profiles returns both presets and org-scoped profiles
  - Clone preset creates an editable org-scoped copy
  - Preset profiles are read-only (cannot be modified or deleted)
  - tag_actions validation enforces 8-char hex keys and valid action values
  - Non-admin callers cannot modify profiles
"""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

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


def _make_profile_row(
    profile_id: int = 1,
    name: str = "Strict",
    base_profile: str = "strict",
    is_preset: bool = True,
    org_id=None,
    tag_actions: dict | None = None,
) -> dict:
    return {
        "id": profile_id,
        "org_id": org_id,
        "name": name,
        "description": "Test profile",
        "base_profile": base_profile,
        "tag_actions": tag_actions or {"00100010": "remove"},
        "is_preset": is_preset,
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


# ── Tests: list ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_profiles_returns_presets_and_org_profiles(app):
    """List returns both preset (org_id=None) and org-scoped profiles."""
    profiles = [
        _make_profile_row(1, "Strict", is_preset=True, org_id=None),
        _make_profile_row(2, "AI-Friendly", is_preset=True, org_id=None),
        _make_profile_row(3, "Custom", is_preset=False, org_id=ORG_ID),
    ]
    pool, _ = _make_pool(fetch_result=profiles)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get(
            "/profiles",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    result = resp.json()["profiles"]
    assert len(result) == 3
    names = [p["name"] for p in result]
    assert "Strict" in names
    assert "Custom" in names
    app.dependency_overrides.clear()


# ── Tests: export (YAML) ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_export_profile_returns_yaml(app):
    """Export returns a YAML document with the portable profile fields."""
    import yaml

    row = _make_profile_row(
        3, "My Custom Strict", base_profile="strict", is_preset=False, org_id=ORG_ID,
        tag_actions={"00100010": "remove", "00100040": "keep"},
    )
    pool, _ = _make_pool(fetchrow_result=row)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get(
            "/profiles/3/export",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/yaml")
    assert 'filename="my-custom-strict.yaml"' in resp.headers["content-disposition"]

    doc = yaml.safe_load(resp.text)
    assert doc["name"] == "My Custom Strict"
    assert doc["base_profile"] == "strict"
    assert doc["tag_actions"] == {"00100010": "remove", "00100040": "keep"}
    # DB-internal fields must not leak into the export
    assert "id" not in doc
    assert "org_id" not in doc
    assert "is_preset" not in doc
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_export_preset_is_allowed(app):
    """Presets are exportable too (read-only does not block download)."""
    row = _make_profile_row(1, "Strict", is_preset=True, org_id=None)
    pool, _ = _make_pool(fetchrow_result=row)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get(
            "/profiles/1/export",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_export_returns_404_for_unknown_profile(app):
    """Export of a non-existent profile returns 404."""
    pool, _ = _make_pool(fetchrow_result=None)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get(
            "/profiles/999/export",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"
    app.dependency_overrides.clear()


# ── Tests: clone ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_clone_preset_creates_org_scoped_copy(app):
    """Cloning a preset produces an is_preset=false copy in the org."""
    source_row = _make_profile_row(1, "Strict", is_preset=True, org_id=None)
    cloned_row = _make_profile_row(
        10, "My Custom Strict", is_preset=False, org_id=ORG_ID,
        tag_actions={"00100010": "remove"},
    )

    pool, conn = _make_pool()

    async def mock_fetchrow(query, *args, **kwargs):
        if "INSERT" in query.upper():
            return cloned_row
        return source_row

    conn.fetchrow.side_effect = mock_fetchrow

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/profiles/clone/1",
            json={"name": "My Custom Strict"},
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "My Custom Strict"
    assert body["is_preset"] is False
    assert body["org_id"] == ORG_ID
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_clone_returns_404_for_unknown_source(app):
    """Returns 404 when source profile does not exist."""
    pool, conn = _make_pool(fetchrow_result=None)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/profiles/clone/999",
            json={"name": "Clone of Nothing"},
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"
    app.dependency_overrides.clear()


# ── Tests: preset protection ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_update_preset_is_forbidden(app):
    """Preset profiles cannot be modified (403 preset_readonly)."""
    preset_row = _make_profile_row(1, "Strict", is_preset=True, org_id=None)
    pool, _ = _make_pool(fetchrow_result=preset_row)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.patch(
            "/profiles/1",
            json={"name": "Hacked Strict"},
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "preset_readonly"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_delete_preset_is_forbidden(app):
    """Preset profiles cannot be deleted (403 preset_readonly)."""
    preset_row = _make_profile_row(1, "Strict", is_preset=True, org_id=None)
    pool, _ = _make_pool(fetchrow_result=preset_row)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.delete(
            "/profiles/1",
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "preset_readonly"
    app.dependency_overrides.clear()


# ── Tests: tag_actions validation ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_update_profile_rejects_invalid_tag_action(app):
    """tag_actions with unknown action values are rejected with 422."""
    custom_row = _make_profile_row(5, "Custom", is_preset=False, org_id=ORG_ID)
    pool, _ = _make_pool(fetchrow_result=custom_row)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.patch(
            "/profiles/5",
            json={"tag_actions": {"00100010": "scramble"}},  # invalid action
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_tag_actions"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_update_profile_rejects_bad_tag_key_format(app):
    """tag_actions keys that are not 8-char hex are rejected with 422."""
    custom_row = _make_profile_row(5, "Custom", is_preset=False, org_id=ORG_ID)
    pool, _ = _make_pool(fetchrow_result=custom_row)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.patch(
            "/profiles/5",
            json={"tag_actions": {"PatientName": "remove"}},  # keyword, not hex
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "invalid_tag_actions"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_update_profile_accepts_valid_tag_actions(app):
    """Valid tag_actions update is accepted."""
    custom_row = _make_profile_row(5, "Custom", is_preset=False, org_id=ORG_ID)
    pool, conn = _make_pool(fetchrow_result=custom_row)

    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.patch(
            "/profiles/5",
            json={"tag_actions": {"00100010": "remove", "00100040": "keep"}},
            headers={"Authorization": f"Bearer {_make_token()}"},
        )

    assert resp.status_code == 200
    app.dependency_overrides.clear()


# ── Tests: non-admin access control ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_clone_requires_admin(app):
    """Non-admin users cannot clone profiles."""
    pool, _ = _make_pool()
    from app import db
    app.dependency_overrides[db.get_pool] = lambda: pool

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.post(
            "/profiles/clone/1",
            json={"name": "Clone"},
            headers={"Authorization": f"Bearer {_make_token(role='readonly')}"},
        )

    assert resp.status_code == 403
    app.dependency_overrides.clear()
