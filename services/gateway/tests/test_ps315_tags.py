"""GET /cli/ps315-tags serves the full PS3.15 Table E.1-1 to the dashboard."""

from datetime import datetime, timedelta, timezone

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app

# Same secret the other gateway tests use (matches the app config under test).
JWT_SECRET = "test_gateway_secret_32_bytes_xyz!"
ORG_ID = "demo-org"


def _make_token(role: str = "admin") -> str:
    now = datetime.now(tz=timezone.utc)
    return jwt.encode(
        {"sub": "user", "org_id": ORG_ID, "role": role, "iat": now,
         "exp": now + timedelta(hours=1)},
        JWT_SECRET, algorithm="HS256",
    )


@pytest.mark.asyncio
async def test_ps315_tags_returns_full_table(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    headers = {"Authorization": f"Bearer {_make_token()}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get("/cli/ps315-tags", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["version"] == "2024b"
    tags = body["tags"]
    # The full table is ~600 attributes, not the old 39.
    assert len(tags) > 500
    by_tag = {t["tag"]: t for t in tags}
    # Action-accurate spot checks.
    assert by_tag["00100010"]["action"] == "blank"      # PatientName (Z)
    assert by_tag["00080018"]["action"] == "remap_uid"  # SOPInstanceUID (U)
    assert by_tag["00081070"]["action"] == "remove"     # OperatorsName (X)
    # Shape contract the dashboard relies on.
    for key in ("tag", "keyword", "action", "conditional"):
        assert key in tags[0]


@pytest.mark.asyncio
async def test_ps315_tags_requires_auth(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get("/cli/ps315-tags")
    assert resp.status_code in (401, 403)
