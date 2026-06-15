"""Auth router — POST /auth/token (JWT issuance).

Authenticates against the `users` table in the alias_ledger DB. The built-in
admin/readonly accounts are seeded into that table on startup, and additional
accounts are created via the Access Control portal. An env-hash fallback is
kept for the two default accounts so login still works if the DB seed failed.
"""

import logging
from datetime import datetime, timedelta, timezone

import asyncpg
import jwt
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field

from .. import db, users_store
from ..config import AuthSettings

logger = logging.getLogger(__name__)

router = APIRouter()

# Dummy argon2 hash used to keep the failure path constant-time (anti-enumeration).
_DUMMY_HASH = "$argon2id$v=19$m=65536,t=2,p=1$ZHVtbXlzYWx0$RdescudvJCsgt3ub+b+dWRWJTmaaJObG"


def _get_settings() -> AuthSettings:
    return AuthSettings()


def _env_fallback_user(username: str, settings: AuthSettings) -> dict | None:
    """The two built-in accounts, resolved from env hashes.

    Used only when the DB has no row for the username (e.g. seed not yet run).
    """
    table = {
        "admin": {"role": "admin", "password_hash": settings.auth_admin_password_hash},
        "readonly": {"role": "readonly", "password_hash": settings.auth_readonly_password_hash},
    }
    entry = table.get(username)
    if not entry or not entry["password_hash"]:
        return None
    perms = sorted(users_store.PERMISSIONS) if entry["role"] == "admin" else []
    return {
        "username": username,
        "org_id": settings.demo_org_id,
        "role": entry["role"],
        "permissions": perms,
        "password_hash": entry["password_hash"],
        "is_active": True,
    }


def _issue_token(user: dict, settings: AuthSettings) -> str:
    now = datetime.now(tz=timezone.utc)
    role = user["role"]
    permissions = (
        sorted(users_store.PERMISSIONS) if role == "admin"
        else list(user.get("permissions") or [])
    )
    payload = {
        "sub": user["username"],
        "org_id": user["org_id"],
        "role": role,
        "permissions": permissions,
        "iat": now,
        "exp": now + timedelta(minutes=settings.token_expire_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


@router.post("/auth/token")
async def login(
    form: OAuth2PasswordRequestForm = Depends(),
    settings: AuthSettings = Depends(_get_settings),
    pool: asyncpg.Pool = Depends(db.get_pool),
):
    """Issue a JWT after verifying credentials against the users table.

    Accepts application/x-www-form-urlencoded with username + password fields
    (standard OAuth2 password flow — compatible with OpenAPI UI and curl).
    """
    user = await users_store.get_user(pool, settings.demo_org_id, form.username)
    if user is None:
        user = _env_fallback_user(form.username, settings)

    # Constant-time failure path — always verify a hash even for unknown or
    # pending (passwordless) users to avoid enumeration via timing.
    hash_to_verify = (user.get("password_hash") if user else None) or _DUMMY_HASH
    valid = users_store.verify_password(form.password, hash_to_verify)

    is_active = user and user.get("is_active", True) and user.get("status", "active") == "active"
    if not user or not valid or not is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = _issue_token(user, settings)
    return {
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": settings.token_expire_minutes * 60,
    }


class AcceptInviteBody(BaseModel):
    password: str = Field(min_length=8, max_length=256)


@router.get("/auth/invite/{token}")
async def get_invite(token: str, pool: asyncpg.Pool = Depends(db.get_pool)) -> dict:
    """Public: validate an invite token and return who it's for (for display)."""
    invite = await users_store.get_invite(pool, token)
    if invite is None:
        raise HTTPException(status_code=404, detail="This invitation is invalid or has expired")
    return {"email": invite["email"], "display_name": invite.get("display_name")}


@router.post("/auth/invite/{token}")
async def accept_invite(
    token: str,
    body: AcceptInviteBody,
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> dict:
    """Public: set the password for a pending account and activate it."""
    result = await users_store.accept_invite(pool, token, body.password)
    if result is None:
        raise HTTPException(status_code=400, detail="This invitation is invalid or has expired")
    return {"email": result["email"], "status": "active"}
