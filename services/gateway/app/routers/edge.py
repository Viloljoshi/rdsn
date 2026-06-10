"""Edge node control-plane endpoints.

    POST /edge/enroll   — exchange a per-org enrollment secret for an edge JWT
    GET  /edge/config   — return the org's anonymisation profiles (edge-authed)

Edge JWTs are signed with a SEPARATE key (``edge_jwt_secret``) and carry
``aud="edge"`` so they cannot be used on user/admin routes (and vice-versa). The
edge generates and holds its OWN vault master key locally — it is never sent here,
which is what keeps central free of any means to re-identify PHI.

Data ingest (POST /edge/studies) and result polling (GET /edge/results) are added
in Units 4 and 5.
"""

import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import jwt
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from .. import db
from ..config import GatewaySettings
from ..dependencies import EDGE_AUDIENCE, _get_settings, require_edge

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/edge", tags=["edge"])


class EnrollRequest(BaseModel):
    org_id: str
    enroll_secret: str


def _issue_edge_token(edge_id: str, org_id: str, settings: GatewaySettings) -> tuple[str, int]:
    """Sign an edge JWT. Returns (token, expires_in_seconds)."""
    now = datetime.now(tz=timezone.utc)
    expires_in = settings.edge_token_expire_hours * 3600
    payload = {
        "sub": edge_id,
        "edge_id": edge_id,
        "org_id": org_id,
        "role": "edge",
        "aud": EDGE_AUDIENCE,
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": now + timedelta(hours=settings.edge_token_expire_hours),
    }
    return jwt.encode(payload, settings.edge_jwt_secret, algorithm="HS256"), expires_in


@router.post("/enroll")
async def enroll(body: EnrollRequest, settings: GatewaySettings = Depends(_get_settings)) -> dict:
    """Enroll an edge node and issue its edge JWT.

    Validates a per-org enrollment secret (operationally short-TTL / rotated).
    Returns a fresh edge_id and a bounded-lifetime edge token. The edge stores the
    token and generates its own vault master key locally (never uploaded).
    """
    # Feature gating: enrollment is unavailable unless both secrets are configured.
    if not settings.edge_jwt_secret or not settings.edge_enroll_secret:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    # Constant-time comparison to avoid leaking the secret via timing.
    if not secrets.compare_digest(body.enroll_secret, settings.edge_enroll_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid enrollment secret"
        )

    edge_id = uuid.uuid4().hex
    token, expires_in = _issue_edge_token(edge_id, body.org_id, settings)
    logger.info("edge enrolled: edge_id=%s org=%s", edge_id, body.org_id)
    return {
        "edge_id": edge_id,
        "org_id": body.org_id,
        "edge_token": token,
        "token_type": "Bearer",
        "expires_in": expires_in,
    }


@router.get("/config")
async def get_config(
    edge: dict = Depends(require_edge),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> dict:
    """Return anonymisation profiles for the edge's org (best-effort, for caching).

    The edge defaults to Strict if this is empty/unavailable.
    """
    org_id = edge["org_id"]
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, name, base_profile, tag_actions
            FROM anon_profiles
            WHERE org_id = $1 OR org_id IS NULL OR is_preset = TRUE
            ORDER BY id
            """,
            org_id,
        )
    profiles = [
        {
            "id": r["id"],
            "name": r["name"],
            "base_profile": r["base_profile"],
            "tag_actions": r["tag_actions"],
        }
        for r in rows
    ]
    return {"org_id": org_id, "profiles": profiles}
