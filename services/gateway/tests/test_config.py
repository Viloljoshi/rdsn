"""Tests for the gateway /config/auto-send endpoint, focused on the protocol
selection (DICOM C-STORE vs DICOMweb STOW-RS) added for hospital delivery.

DB writes are mocked via a pool override; validation rejections happen before
any DB access, so most tests don't need a working pool.
"""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

JWT_SECRET = "test_gateway_secret_32_bytes_xyz!"
ORG_ID = "demo-org"


def _make_token(role: str = "admin") -> str:
    now = datetime.now(tz=timezone.utc)
    return jwt.encode(
        {"sub": "admin_user", "org_id": ORG_ID, "role": role, "iat": now,
         "exp": now + timedelta(hours=1)},
        JWT_SECRET, algorithm="HS256",
    )


def _make_pool():
    conn = AsyncMock()
    conn.fetchrow.return_value = {"value": "x"}

    @asynccontextmanager
    async def _txn():
        yield

    conn.transaction = lambda: _txn()

    pool = MagicMock()

    @asynccontextmanager
    async def _acquire():
        yield conn

    pool.acquire = _acquire
    return pool, conn


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv("DATABASE_URL", "postgresql://x:x@localhost/x")
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    from app.main import create_app
    return create_app()


async def _patch_auto_send(app, body):
    from app import db
    pool, _ = _make_pool()
    app.dependency_overrides[db.get_pool] = lambda: pool
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            return await ac.patch(
                "/config/auto-send",
                json=body,
                headers={"Authorization": f"Bearer {_make_token()}"},
            )
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_custom_pacs_dicomweb_https_accepted(app):
    resp = await _patch_auto_send(app, {
        "mode": "custom_pacs",
        "protocol": "dicomweb",
        "destination_url": "https://pacs.example.com/dicomweb",
    })
    assert resp.status_code == 200
    assert resp.json()["protocol"] == "dicomweb"


@pytest.mark.asyncio
async def test_custom_pacs_dicomweb_requires_https(app):
    resp = await _patch_auto_send(app, {
        "mode": "custom_pacs",
        "protocol": "dicomweb",
        "destination_url": "http://pacs.example.com/dicomweb",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_custom_pacs_dicomweb_requires_url(app):
    resp = await _patch_auto_send(app, {
        "mode": "custom_pacs",
        "protocol": "dicomweb",
        "destination_url": "",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_custom_pacs_cstore_requires_host(app):
    resp = await _patch_auto_send(app, {
        "mode": "custom_pacs",
        "protocol": "cstore",
        "destination_ae": "PACS",
        "destination_host": "",
        "destination_port": 11112,
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_custom_pacs_cstore_accepted(app):
    resp = await _patch_auto_send(app, {
        "mode": "custom_pacs",
        "protocol": "cstore",
        "destination_ae": "PACS",
        "destination_host": "pacs.example.com",
        "destination_port": 11112,
    })
    assert resp.status_code == 200
    assert resp.json()["protocol"] == "cstore"


@pytest.mark.asyncio
async def test_invalid_protocol_rejected(app):
    resp = await _patch_auto_send(app, {"mode": "custom_pacs", "protocol": "ftp"})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_off_mode_ignores_protocol(app):
    resp = await _patch_auto_send(app, {"mode": "off"})
    assert resp.status_code == 200
