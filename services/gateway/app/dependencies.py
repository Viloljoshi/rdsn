"""FastAPI dependency providers for JWT authentication and RBAC.

Usage:
    # Protect a router (all routes require valid JWT):
    router = APIRouter(dependencies=[Depends(get_current_user)])

    # Require admin role on a specific route:
    @router.delete("/studies/{alias_id}", dependencies=[Depends(require_admin)])

    # Inject the user dict into a handler:
    @router.get("/studies")
    def list_studies(user: dict = Depends(get_current_user)):
        org_id = user["org_id"]
"""

from functools import lru_cache

import asyncpg
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer

from . import db
from .config import GatewaySettings

_oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/token")

# Audience claim that distinguishes edge tokens from user/admin tokens.
EDGE_AUDIENCE = "edge"


@lru_cache(maxsize=1)
def _get_settings() -> GatewaySettings:
    return GatewaySettings()


def get_current_user(
    token: str = Depends(_oauth2_scheme),
    settings: GatewaySettings = Depends(_get_settings),
) -> dict:
    """Decode and validate a Bearer JWT.

    Returns the decoded payload dict with keys: sub, org_id, role, exp, iat.
    Raises 401 on any JWT error (expired, invalid signature, malformed).
    """
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    return payload


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    """Dependency that requires admin role. Returns the user dict on success."""
    if user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin role required",
        )
    return user


def require_demo_mode(settings: GatewaySettings = Depends(_get_settings)) -> None:
    """Dependency that 404s when DEMO_MODE is not enabled.

    Routes behind this dependency are indistinguishable from nonexistent routes
    in production, preserving the principle that demo tooling is unreachable
    unless explicitly enabled.
    """
    if not settings.demo_mode:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


async def require_edge(
    token: str = Depends(_oauth2_scheme),
    settings: GatewaySettings = Depends(_get_settings),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> dict:
    """Authenticate an enrolled edge node.

    Edge tokens are signed with ``edge_jwt_secret`` (NOT the user/admin
    ``jwt_secret``) and carry ``aud="edge"``. Decoding with the edge secret +
    audience means:
      - an admin/user token (no aud, wrong key) is rejected here, and
      - an edge token is rejected by ``get_current_user`` (which passes no
        audience — PyJWT raises on a present-but-unverified aud).
    A revocation-list check on ``edge_id`` cuts off a decommissioned/compromised
    edge without rotating the signing key.
    """
    if not settings.edge_jwt_secret:
        # Edge auth not configured — treat edge routes as unavailable.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    try:
        payload = jwt.decode(
            token,
            settings.edge_jwt_secret,
            algorithms=["HS256"],
            audience=EDGE_AUDIENCE,
        )
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired edge token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    edge_id = payload.get("edge_id")
    if not edge_id or payload.get("role") != "edge":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Edge role required")

    async with pool.acquire() as conn:
        revoked = await conn.fetchrow(
            "SELECT 1 FROM edge_revocations WHERE edge_id = $1", edge_id
        )
    if revoked is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Edge enrollment has been revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload
