"""Tests for the edge CLI install command endpoints.

Covers:
  - POST /cli/package returns JSON with mac/linux/windows commands (short URL, not JWT)
  - GET /cli/download/{os} serves the binary + SHA256 header (public)
  - GET /cli/install/{id} returns a bash/PS1 script on first call
  - GET /cli/install/{id} returns 410 on second call (single-use)
  - GET /cli/install/{id} returns 410 for unknown/expired ID
  - Non-admin callers get 403 on POST /cli/package
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

JWT_SECRET = "test_gateway_secret_32_bytes_xyz!"
ORG_ID = "demo-org"


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _make_token(role: str = "admin", org_id: str = ORG_ID) -> str:
    now = datetime.now(tz=timezone.utc)
    return jwt.encode(
        {"sub": "user", "org_id": org_id, "role": role,
         "iat": now, "exp": now + timedelta(hours=1)},
        JWT_SECRET, algorithm="HS256",
    )


def _make_redis_mock(stored_payload: dict | None = None):
    """Return a MagicMock redis client.

    stored_payload: if set, eval() returns the JSON-encoded payload (first call).
    None simulates a missing / already-consumed key.
    """
    redis = MagicMock()

    # _store_install_payload calls redis.set() — always succeeds.
    redis.set.return_value = True

    # _fetch_and_consume_payload calls redis.eval() with a Lua script.
    if stored_payload is not None:
        payload_json = json.dumps(stored_payload).encode()
        redis.eval.return_value = payload_json
    else:
        redis.eval.return_value = None  # key not found / already consumed

    return redis


def _make_sample_payload(gateway_url: str = "https://platform.example.com:8000") -> dict:
    import tomli_w
    config_toml   = tomli_w.dumps({"gateway_url": gateway_url, "org_id": ORG_ID,
                                    "edge_ae": "RS_EDGE", "edge_listen_port": 11119,
                                    "review_required": False, "ledger_passphrase_required": False})
    profiles_toml = tomli_w.dumps({"default": "strict",
                                    "profiles": {"strict": {"base_profile": "strict", "tag_actions": {}}}})
    edge_token    = jwt.encode({"sub": "edge-test", "org_id": ORG_ID, "role": "edge"},
                                JWT_SECRET, algorithm="HS256")
    return {
        "cfg": base64.b64encode(config_toml.encode()).decode(),
        "prf": base64.b64encode(profiles_toml.encode()).decode(),
        "etk": edge_token,
    }


@pytest.fixture
def binary_dir(tmp_path, monkeypatch):
    """Patch _BINARY_DIR to a temp dir with fake binaries."""
    import app.routers.cli_package as mod
    monkeypatch.setattr(mod, "_BINARY_DIR", tmp_path)
    for name in ("rshield-mac-arm64", "rshield-mac-intel", "rshield-linux", "rshield-windows.exe"):
        (tmp_path / name).write_bytes(b"fake-binary-" + name.encode())
    return tmp_path


@pytest.fixture
def app(monkeypatch, binary_dir):
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("FRONTEND_ORIGIN", "http://localhost:3001")
    monkeypatch.setenv("AUTH_SERVICE_URL", "http://auth:8001")
    from app.main import create_app
    return create_app()


def _override_redis(app, redis_mock):
    from app.redis_client import get_client
    app.dependency_overrides[get_client] = lambda: redis_mock


# ── POST /cli/package ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_build_package_returns_short_commands(app):
    """Commands must be short — they contain a 16-char ID, not a JWT."""
    redis = _make_redis_mock(stored_payload=None)  # set() is all that's called here
    _override_redis(app, redis)
    token = _make_token(role="admin")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/cli/package",
            json={
                "site_name": "test-hospital",
                "gateway_url": "https://platform.example.com:8000",
                "profiles": {"strict": {"base_profile": "strict", "tag_actions": {}}},
                "default_profile": "strict",
            },
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert "mac_arm64" in data and "mac_intel" in data and "linux" in data and "windows" in data
    assert data["expires_in_minutes"] == 15

    # Commands must be short — well under 200 chars.
    assert len(data["linux"])     < 200, f"linux command too long: {len(data['linux'])} chars"
    assert len(data["mac_arm64"]) < 200
    assert len(data["mac_intel"]) < 200
    assert len(data["windows"])   < 200

    # Must point at the right gateway and contain /cli/install/
    assert "platform.example.com" in data["linux"]
    assert "/cli/install/" in data["linux"]
    assert "?os=linux"     in data["linux"]
    assert "?os=mac-arm64" in data["mac_arm64"]
    assert "?os=mac-intel" in data["mac_intel"]
    assert "?os=windows"   in data["windows"]

    # Verify redis.set was called once (payload stored)
    redis.set.assert_called_once()


@pytest.mark.asyncio
async def test_build_package_requires_admin(app):
    redis = _make_redis_mock()
    _override_redis(app, redis)
    token = _make_token(role="readonly")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/cli/package",
            json={"site_name": "x", "gateway_url": "https://gw", "profiles": {}},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 403


# ── GET /cli/download/{os} ────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("os_name,filename", [
    ("linux",     "rshield"),
    ("mac-arm64", "rshield"),
    ("mac-intel", "rshield"),
    ("windows",   "rshield.exe"),
])
async def test_download_binary_public(app, os_name, filename):
    """Binary download requires no auth."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/cli/download/{os_name}")

    assert resp.status_code == 200, resp.text
    assert resp.headers["content-disposition"] == f'attachment; filename="{filename}"'
    assert "x-binary-sha256" in resp.headers
    assert resp.headers["x-binary-sha256"] == hashlib.sha256(resp.content).hexdigest()


@pytest.mark.asyncio
async def test_download_binary_invalid_os(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/cli/download/beos")
    assert resp.status_code == 400


# ── GET /cli/install/{id} — happy path ───────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("os_name,check_str", [
    ("linux",     "sha256sum"),
    ("mac-arm64", "shasum"),
    ("mac-intel", "shasum"),
    ("windows",   "Invoke-WebRequest"),
])
async def test_install_script_first_use(app, os_name, check_str):
    """First call returns the install script for the correct OS."""
    payload = _make_sample_payload()
    redis   = _make_redis_mock(stored_payload=payload)
    _override_redis(app, redis)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/cli/install/a1b2c3d4e5f60718?os={os_name}")

    assert resp.status_code == 200, resp.text
    body = resp.text
    assert check_str in body
    # Script must contain config + profiles (as base64 vars)
    assert "CONFIG_B64" in body or "FromBase64String" in body


@pytest.mark.asyncio
async def test_install_script_single_use(app):
    """Second call (or an already-consumed ID) returns 410."""
    redis = _make_redis_mock(stored_payload=None)  # eval returns None → already used
    _override_redis(app, redis)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/cli/install/deadbeef12345678?os=linux")

    assert resp.status_code == 410


@pytest.mark.asyncio
async def test_install_script_invalid_os(app):
    payload = _make_sample_payload()
    redis   = _make_redis_mock(stored_payload=payload)
    _override_redis(app, redis)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/cli/install/a1b2c3d4e5f60718?os=plan9")

    assert resp.status_code == 400


# ── Assurance Gate verdicts (POST /cli/gate/result, GET /cli/gate/results) ──────

from contextlib import asynccontextmanager  # noqa: E402
from unittest.mock import AsyncMock  # noqa: E402

GATE_RESULT_ID = "770e8400-e29b-41d4-a716-446655440000"
_GATE_NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


def _make_pool(conn):
    """Wrap a mock conn in an async-context-manager pool."""
    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield conn

    pool.acquire = _acquire
    return pool


def _override_pool(app, conn):
    from app import db
    pool = _make_pool(conn)
    app.dependency_overrides[db.get_pool] = lambda: pool
    return conn


def _gate_row(status="fail", state="phi_present"):
    return {
        "id": GATE_RESULT_ID,
        "site": "general-hospital",
        "cli_name": "ER Scanner Edge",
        "study_uid_alias": "20240101.1.20",
        "status": status,
        "state": state,
        "indicators": ["PatientName still present", "burnt-in text region(s) flagged"],
        "confidence": 0.93,
        "instance_count": 12,
        "created_at": _GATE_NOW,
    }


@pytest.mark.asyncio
async def test_gate_result_persists_verdict(app):
    """POST /cli/gate/result writes the verdict to gate_results and confirms receipt."""
    conn = AsyncMock()
    _override_pool(app, conn)
    token = _make_token(role="admin")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/cli/gate/result",
            json={
                "study_uid_alias": "20240101.1.20",
                "status": "fail",
                "state": "phi_present",
                "indicators": ["PatientName still present"],
                "confidence": 0.93,
                "instance_count": 12,
                "site": "general-hospital",
            },
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"received": True, "status": "fail"}
    conn.execute.assert_awaited_once()
    sql = conn.execute.await_args.args[0]
    assert "INSERT INTO gate_results" in sql


@pytest.mark.asyncio
async def test_gate_result_rejects_bad_status(app):
    conn = AsyncMock()
    _override_pool(app, conn)
    token = _make_token(role="admin")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/cli/gate/result",
            json={"study_uid_alias": "x", "status": "maybe"},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 422
    conn.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_gate_result_accepts_edge_token(app):
    """The edge gate posts with its edge-role token (like /edge/studies/status),
    not an admin token — it must be accepted and persisted."""
    conn = AsyncMock()
    _override_pool(app, conn)
    token = _make_token(role="edge")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/cli/gate/result",
            json={"study_uid_alias": "x", "status": "pass"},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert resp.status_code == 200, resp.text
    conn.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_gate_result_requires_auth(app):
    conn = AsyncMock()
    _override_pool(app, conn)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/cli/gate/result",
            json={"study_uid_alias": "x", "status": "pass"},
        )
    assert resp.status_code == 401
    conn.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_list_gate_results_scoped_to_org(app):
    conn = AsyncMock()
    conn.fetch.return_value = [_gate_row()]
    _override_pool(app, conn)
    token = _make_token(role="admin")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/cli/gate/results",
                                headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert len(data["results"]) == 1
    assert data["results"][0]["status"] == "fail"
    # org scoping: org_id is the first bind param.
    assert conn.fetch.await_args.args[1] == ORG_ID


@pytest.mark.asyncio
async def test_list_gate_results_requires_auth(app):
    conn = AsyncMock()
    _override_pool(app, conn)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/cli/gate/results")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_get_gate_result_detail(app):
    conn = AsyncMock()
    conn.fetchrow.return_value = _gate_row()
    _override_pool(app, conn)
    token = _make_token(role="admin")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/cli/gate/results/{GATE_RESULT_ID}",
                                headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["id"] == GATE_RESULT_ID
    assert data["state"] == "phi_present"
    assert "burnt-in text region(s) flagged" in data["indicators"]


@pytest.mark.asyncio
async def test_get_gate_result_cross_org_returns_404(app):
    conn = AsyncMock()
    conn.fetchrow.return_value = None  # org mismatch → no row
    _override_pool(app, conn)
    token = _make_token(role="admin")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/cli/gate/results/{GATE_RESULT_ID}",
                                headers={"Authorization": f"Bearer {token}"})

    assert resp.status_code == 404
