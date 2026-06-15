"""Internal user-management endpoints (consumed by the gateway, admin-only).

Not JWT-protected at the auth layer — the auth service is internal-only and the
gateway is the single ingress that enforces RBAC. Account creation is invite-based:
POST creates a pending (passwordless) account and emails a tokened link; the
invitee sets their password via the public /auth/invite endpoints.
"""

import asyncio
import logging

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from .. import db, emailer, users_store
from ..config import AuthSettings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal/users", tags=["users"])


def _settings() -> AuthSettings:
    return AuthSettings()


class InviteUserRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    display_name: str | None = Field(default=None, max_length=120)
    role: str = Field(default="readonly")
    permissions: list[str] = Field(default_factory=list)
    org_id: str = Field(min_length=1)
    created_by: str = Field(default="system")


class UpdateUserRequest(BaseModel):
    role: str = Field(default="readonly")
    permissions: list[str] = Field(default_factory=list)
    org_id: str = Field(min_length=1)


def _serialise(user: dict) -> dict:
    created = user.get("created_at")
    expires = user.get("invite_expires_at")
    role = user["role"]
    perms = sorted(users_store.PERMISSIONS) if role == "admin" else list(user.get("permissions") or [])
    return {
        "id": user.get("id"),
        "username": user["username"],
        "email": user.get("email") or user["username"],
        "display_name": user.get("display_name"),
        "role": role,
        "permissions": perms,
        "status": user.get("status", "active"),
        "org_id": user["org_id"],
        "is_active": user.get("is_active", True),
        "created_by": user.get("created_by"),
        "created_at": created.isoformat() if created else None,
        "invite_expires_at": expires.isoformat() if expires else None,
    }


def _validate(role: str, permissions: list[str]) -> None:
    if role not in users_store.VALID_ROLES:
        raise HTTPException(status_code=422, detail=f"Invalid role '{role}'. Allowed: {sorted(users_store.VALID_ROLES)}")
    unknown = [p for p in permissions if p not in users_store.PERMISSIONS]
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown permissions: {unknown}")


def _invite_url(settings: AuthSettings, token: str) -> str:
    base = settings.dashboard_base_url.rstrip("/")
    return f"{base}/accept-invite?token={token}"


async def _send_invite(settings: AuthSettings, email: str, display_name: str | None, token: str) -> bool:
    """Send the invite email off the event loop. Best-effort (never raises)."""
    return await asyncio.to_thread(
        emailer.send_invite_email,
        host=settings.smtp_host, port=settings.smtp_port,
        user=settings.smtp_user, password=settings.smtp_password,
        sender=settings.smtp_from, to_email=email, display_name=display_name,
        invite_url=_invite_url(settings, token), ttl_hours=settings.invite_ttl_hours,
    )


@router.get("")
async def list_users(org_id: str, pool: asyncpg.Pool = Depends(db.get_pool)) -> dict:
    users = await users_store.list_users(pool, org_id)
    serialised = [_serialise(u) for u in users]
    return {
        "users": serialised,
        "count": len(serialised),
        "admin_count": sum(1 for u in serialised if u["role"] == "admin"),
        "pending_count": sum(1 for u in serialised if u["status"] == "pending"),
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def invite_user(
    body: InviteUserRequest,
    pool: asyncpg.Pool = Depends(db.get_pool),
    settings: AuthSettings = Depends(_settings),
) -> dict:
    email = body.email.strip().lower()
    if "@" not in email:
        raise HTTPException(status_code=422, detail="A valid email address is required")
    _validate(body.role, body.permissions)
    try:
        user, token = await users_store.create_invite(
            pool, body.org_id, email, body.display_name, body.role,
            body.permissions, body.created_by, settings.invite_ttl_hours,
        )
    except asyncpg.UniqueViolationError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"A user with email '{email}' already exists")

    emailed = await _send_invite(settings, email, body.display_name, token)
    logger.info("user invited", extra={"email": email, "role": body.role, "emailed": emailed})
    result = _serialise(user)
    result["email_sent"] = emailed
    result["invite_url"] = _invite_url(settings, token)
    return result


@router.post("/{email}/resend")
async def resend_invite(
    email: str,
    org_id: str,
    pool: asyncpg.Pool = Depends(db.get_pool),
    settings: AuthSettings = Depends(_settings),
) -> dict:
    out = await users_store.regenerate_invite(pool, org_id, email.lower(), settings.invite_ttl_hours)
    if out is None:
        raise HTTPException(status_code=404, detail="No pending invitation for that user")
    user, token = out
    emailed = await _send_invite(settings, user["email"], user.get("display_name"), token)
    result = _serialise(user)
    result["email_sent"] = emailed
    result["invite_url"] = _invite_url(settings, token)
    return result


@router.patch("/{identifier}")
async def update_user(
    identifier: str,
    body: UpdateUserRequest,
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> dict:
    _validate(body.role, body.permissions)
    if identifier == users_store.PROTECTED_USERNAME and body.role != "admin":
        raise HTTPException(status_code=400, detail="The built-in admin account must remain an administrator")
    updated = await users_store.update_user(pool, body.org_id, identifier, body.role, body.permissions)
    if updated is None:
        raise HTTPException(status_code=404, detail="User not found")
    logger.info("user updated", extra={"identifier": identifier, "role": body.role})
    return _serialise(updated)


@router.delete("/{identifier}")
async def delete_user(
    identifier: str,
    org_id: str,
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> dict:
    if identifier == users_store.PROTECTED_USERNAME:
        raise HTTPException(status_code=400, detail="The built-in admin account cannot be removed")
    removed = await users_store.delete_user(pool, org_id, identifier)
    if not removed:
        raise HTTPException(status_code=404, detail="User not found")
    logger.info("user deleted", extra={"identifier": identifier})
    return {"deleted": identifier}
