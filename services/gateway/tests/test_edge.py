"""Tests for the edge control-plane: enrollment, edge auth, audience separation, config."""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

JWT_SECRET = "user_admin_secret_32_bytes_xyz!!"
EDGE_SECRET = "edge_signing_secret_32_bytes_xy!"
ENROLL_SECRET = "enroll-secret-rotate-me"
ORG_ID = "demo-org"


def _admin_token() -> str:
    now = datetime.now(tz=timezone.utc)
    # No `aud` claim — a normal user/admin token.
    return jwt.encode(
        {"sub": "admin", "org_id": ORG_ID, "role": "admin", "iat": now,
         "exp": now + timedelta(hours=1)},
        JWT_SECRET, algorithm="HS256",
    )


def _edge_token(edge_id="edge-1", org=ORG_ID, secret=EDGE_SECRET, aud="edge", role="edge", expired=False) -> str:
    now = datetime.now(tz=timezone.utc)
    exp = now - timedelta(hours=1) if expired else now + timedelta(hours=1)
    payload = {"sub": edge_id, "edge_id": edge_id, "org_id": org, "role": role,
               "jti": "j1", "iat": now, "exp": exp}
    if aud is not None:
        payload["aud"] = aud
    return jwt.encode(payload, secret, algorithm="HS256")


def _make_pool(*, revoked=False, profiles=None):
    conn = AsyncMock()
    conn.fetchrow.return_value = {"x": 1} if revoked else None      # require_edge revocation check
    conn.fetch.return_value = profiles if profiles is not None else []  # config profiles
    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield conn

    pool.acquire = _acquire
    return pool


def _make_settings(**overrides):
    from app.config import GatewaySettings
    base = dict(
        jwt_secret=JWT_SECRET,
        edge_jwt_secret=EDGE_SECRET,
        edge_enroll_secret=ENROLL_SECRET,
        edge_token_expire_hours=720,
    )
    base.update(overrides)
    return GatewaySettings(**base)


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("DATABASE_URL", "postgresql://x:x@localhost/x")
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    from app.main import create_app
    return create_app()


def _wire(app, settings, pool):
    from app import db
    from app.dependencies import _get_settings
    app.dependency_overrides[_get_settings] = lambda: settings
    app.dependency_overrides[db.get_pool] = lambda: pool


async def _client(app):
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ── Enrollment ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_enroll_valid_secret_issues_edge_token(app):
    _wire(app, _make_settings(), _make_pool())
    async with await _client(app) as ac:
        resp = await ac.post("/edge/enroll", json={"org_id": ORG_ID, "enroll_secret": ENROLL_SECRET})
    assert resp.status_code == 200
    body = resp.json()
    assert body["org_id"] == ORG_ID and body["edge_id"]
    # Token is a valid edge token (aud=edge, role=edge), signed with the EDGE secret.
    decoded = jwt.decode(body["edge_token"], EDGE_SECRET, algorithms=["HS256"], audience="edge")
    assert decoded["role"] == "edge" and decoded["edge_id"] == body["edge_id"]
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_enroll_bad_secret_rejected(app):
    _wire(app, _make_settings(), _make_pool())
    async with await _client(app) as ac:
        resp = await ac.post("/edge/enroll", json={"org_id": ORG_ID, "enroll_secret": "wrong"})
    assert resp.status_code == 401
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_enroll_404_when_not_configured(app):
    _wire(app, _make_settings(edge_jwt_secret="", edge_enroll_secret=""), _make_pool())
    async with await _client(app) as ac:
        resp = await ac.post("/edge/enroll", json={"org_id": ORG_ID, "enroll_secret": ENROLL_SECRET})
    assert resp.status_code == 404
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_edge_token_not_signed_by_user_secret(app):
    """An issued edge token must NOT validate against the user/admin jwt_secret."""
    _wire(app, _make_settings(), _make_pool())
    async with await _client(app) as ac:
        resp = await ac.post("/edge/enroll", json={"org_id": ORG_ID, "enroll_secret": ENROLL_SECRET})
    token = resp.json()["edge_token"]
    with pytest.raises(jwt.InvalidTokenError):
        jwt.decode(token, JWT_SECRET, algorithms=["HS256"], audience="edge")
    app.dependency_overrides.clear()


# ── /edge/config + audience separation ────────────────────────────────────────


@pytest.mark.asyncio
async def test_config_with_edge_token(app):
    profiles = [{"id": 1, "name": "Strict", "base_profile": "strict", "tag_actions": {}}]
    _wire(app, _make_settings(), _make_pool(profiles=profiles))
    async with await _client(app) as ac:
        resp = await ac.get("/edge/config", headers={"Authorization": f"Bearer {_edge_token()}"})
    assert resp.status_code == 200
    assert resp.json()["profiles"][0]["name"] == "Strict"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_config_rejects_admin_token(app):
    """An admin token (no aud, signed with jwt_secret) must not pass require_edge."""
    _wire(app, _make_settings(), _make_pool())
    async with await _client(app) as ac:
        resp = await ac.get("/edge/config", headers={"Authorization": f"Bearer {_admin_token()}"})
    assert resp.status_code == 401
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_config_rejects_revoked_edge(app):
    _wire(app, _make_settings(), _make_pool(revoked=True))
    async with await _client(app) as ac:
        resp = await ac.get("/edge/config", headers={"Authorization": f"Bearer {_edge_token()}"})
    assert resp.status_code == 401
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_edge_token_rejected_on_admin_route(app):
    """An edge token (aud=edge) must be rejected by get_current_user on a normal route."""
    _wire(app, _make_settings(), _make_pool())
    async with await _client(app) as ac:
        resp = await ac.get("/config/auto-send", headers={"Authorization": f"Bearer {_edge_token()}"})
    assert resp.status_code == 401
    app.dependency_overrides.clear()


# ── POST /edge/studies (pre-anonymised ingest) ────────────────────────────────


def _make_ingest_pool(*, insert_result, rules):
    """Pool whose conn answers: revocation (None) → INSERT RETURNING → rules fetch."""
    conn = AsyncMock()
    conn.fetchrow.side_effect = [None, insert_result]  # revocation check, then INSERT
    conn.fetch.return_value = rules
    conn.execute.return_value = "UPDATE 1"
    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield conn

    pool.acquire = _acquire
    return pool, conn


def _wire_ingest(app, pool):
    from app import db, minio_client, redis_client
    from app.dependencies import _get_settings
    minio = MagicMock()
    rdb = MagicMock()
    app.dependency_overrides[_get_settings] = lambda: _make_settings()
    app.dependency_overrides[db.get_pool] = lambda: pool
    app.dependency_overrides[minio_client.get_client] = lambda: minio
    app.dependency_overrides[redis_client.get_client] = lambda: rdb
    return minio, rdb


_ALIAS = "550e8400-e29b-41d4-a716-446655440000"


@pytest.mark.asyncio
async def test_ingest_matching_rule_forwards(app):
    rules = [{"id": 5, "destination_id": 9, "conditions": [{"tag": "Modality", "value": "MR"}]}]
    pool, conn = _make_ingest_pool(insert_result={"id": 1}, rules=rules)
    minio, rdb = _wire_ingest(app, pool)
    async with await _client(app) as ac:
        resp = await ac.post(
            "/edge/studies",
            headers={"Authorization": f"Bearer {_edge_token()}"},
            data={"alias_id": _ALIAS, "alias_study_uid": "1.2.3.4", "modality": "MR"},
            files=[("files", ("a.dcm", b"DICOMBYTESA", "application/dicom"))],
        )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "forwarding"
    assert body["matched_destination_id"] == 9
    minio.put_object.assert_called_once()
    rdb.rpush.assert_called_once()
    # forward payload carries the matched destination
    queue, payload = rdb.rpush.call_args.args
    assert queue == "forward_jobs"
    import json
    assert json.loads(payload)["destination_id"] == 9
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ingest_no_matching_rule_holds_at_anonymised(app):
    rules = [{"id": 5, "destination_id": 9, "conditions": [{"tag": "Modality", "value": "CT"}]}]
    pool, conn = _make_ingest_pool(insert_result={"id": 1}, rules=rules)
    minio, rdb = _wire_ingest(app, pool)
    async with await _client(app) as ac:
        resp = await ac.post(
            "/edge/studies",
            headers={"Authorization": f"Bearer {_edge_token()}"},
            data={"alias_id": _ALIAS, "alias_study_uid": "1.2.3.4", "modality": "MR"},
            files=[("files", ("a.dcm", b"DICOMBYTESA", "application/dicom"))],
        )
    assert resp.status_code == 202
    assert resp.json()["status"] == "anonymised"
    rdb.rpush.assert_not_called()
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ingest_idempotent_on_conflict(app):
    # INSERT ... ON CONFLICT DO NOTHING RETURNING id → None means already ingested
    pool, conn = _make_ingest_pool(insert_result=None, rules=[])
    minio, rdb = _wire_ingest(app, pool)
    async with await _client(app) as ac:
        resp = await ac.post(
            "/edge/studies",
            headers={"Authorization": f"Bearer {_edge_token()}"},
            data={"alias_id": _ALIAS, "alias_study_uid": "1.2.3.4", "modality": "MR"},
            files=[("files", ("a.dcm", b"DICOMBYTESA", "application/dicom"))],
        )
    assert resp.status_code == 202
    assert resp.json()["status"] == "already_ingested"
    rdb.rpush.assert_not_called()  # no double-forward on re-POST
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ingest_rejects_admin_token(app):
    pool, conn = _make_ingest_pool(insert_result={"id": 1}, rules=[])
    _wire_ingest(app, pool)
    async with await _client(app) as ac:
        resp = await ac.post(
            "/edge/studies",
            headers={"Authorization": f"Bearer {_admin_token()}"},
            data={"alias_id": _ALIAS, "alias_study_uid": "1.2.3.4"},
            files=[("files", ("a.dcm", b"DICOMBYTESA", "application/dicom"))],
        )
    assert resp.status_code == 401
    app.dependency_overrides.clear()


# ── Result polling + ack ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_list_results_returns_available(app):
    from datetime import datetime, timezone
    conn = AsyncMock()
    conn.fetchrow.return_value = None  # require_edge revocation check
    conn.fetch.return_value = [
        {"alias_id": _ALIAS, "updated_at": datetime(2026, 6, 10, tzinfo=timezone.utc)}
    ]
    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield conn

    pool.acquire = _acquire
    _wire(app, _make_settings(), pool)
    async with await _client(app) as ac:
        resp = await ac.get("/edge/results", headers={"Authorization": f"Bearer {_edge_token()}"})
    assert resp.status_code == 200
    assert resp.json()["results"][0]["alias_id"] == _ALIAS
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ack_advances_only_from_available(app):
    conn = AsyncMock()
    conn.fetchrow.return_value = None       # revocation check
    conn.execute.return_value = "UPDATE 1"  # advanced
    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield conn

    pool.acquire = _acquire
    _wire(app, _make_settings(), pool)
    async with await _client(app) as ac:
        resp = await ac.post(f"/edge/results/{_ALIAS}/ack", headers={"Authorization": f"Bearer {_edge_token()}"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "ai_result_delivered"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ack_noop_when_not_available(app):
    conn = AsyncMock()
    conn.fetchrow.return_value = None       # revocation check
    conn.execute.return_value = "UPDATE 0"  # nothing matched (already delivered / wrong state)
    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield conn

    pool.acquire = _acquire
    _wire(app, _make_settings(), pool)
    async with await _client(app) as ac:
        resp = await ac.post(f"/edge/results/{_ALIAS}/ack", headers={"Authorization": f"Bearer {_edge_token()}"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "noop"
    app.dependency_overrides.clear()
