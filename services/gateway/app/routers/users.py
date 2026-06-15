"""User management endpoints — proxy to the internal auth service.

The auth service owns the `users` table, password hashing, and permission
validation. The gateway is the single external ingress and the RBAC
enforcement point: each route requires a specific permission, the caller's
org_id is taken from their JWT (never the body), and privilege escalation is
blocked (non-admins cannot mint admins or grant user-management permissions).

Endpoints:
    GET    /users              — list users (any user-management permission)
    POST   /users              — create a user (users:create)
    PATCH  /users/{username}   — update role/permissions (users:edit)
    DELETE /users/{username}   — remove a user (users:delete)
"""

import logging
from functools import lru_cache

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..config import GatewaySettings
from ..dependencies import require_permission, require_user_management

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/users", tags=["users"])


@lru_cache(maxsize=1)
def _get_settings() -> GatewaySettings:
    return GatewaySettings()


class InviteUserBody(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    display_name: str | None = Field(default=None, max_length=120)
    role: str = Field(default="readonly")
    permissions: list[str] = Field(default_factory=list)


class UpdateUserBody(BaseModel):
    role: str = Field(default="readonly")
    permissions: list[str] = Field(default_factory=list)


_USER_MGMT_SCOPES = {"users:create", "users:edit", "users:delete"}


def _guard_escalation(actor: dict, role: str, permissions: list[str]) -> None:
    """Prevent a non-admin from minting admins or granting user-management perms."""
    if actor.get("role") == "admin":
        return
    if role == "admin":
        raise HTTPException(status_code=403, detail="Only an administrator can grant Full Access")
    if _USER_MGMT_SCOPES.intersection(permissions or []):
        raise HTTPException(
            status_code=403,
            detail="Only an administrator can grant user-management permissions",
        )


def _auth_base(settings: GatewaySettings) -> str:
    return f"{settings.auth_service_url}/internal/users"


async def _forward(method: str, url: str, **kwargs) -> httpx.Response:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            return await client.request(method, url, **kwargs)
    except httpx.RequestError as exc:
        raise HTTPException(status_code=503, detail="Auth service unavailable") from exc


def _relay(resp: httpx.Response):
    if resp.status_code >= 400:
        detail = "User operation failed"
        try:
            detail = resp.json().get("detail", detail)
        except Exception:
            pass
        raise HTTPException(status_code=resp.status_code, detail=detail)
    return resp.json()


@router.get("")
async def list_users(
    user: dict = Depends(require_user_management),
    settings: GatewaySettings = Depends(_get_settings),
) -> dict:
    resp = await _forward("GET", _auth_base(settings), params={"org_id": user["org_id"]})
    return _relay(resp)


@router.post("", status_code=201)
async def invite_user(
    body: InviteUserBody,
    user: dict = Depends(require_permission("users:create")),
    settings: GatewaySettings = Depends(_get_settings),
) -> dict:
    _guard_escalation(user, body.role, body.permissions)
    payload = {
        "email": body.email.strip(),
        "display_name": body.display_name,
        "role": body.role,
        "permissions": body.permissions,
        "org_id": user["org_id"],
        "created_by": user.get("sub", "admin"),
    }
    resp = await _forward("POST", _auth_base(settings), json=payload)
    return _relay(resp)


@router.post("/{email}/resend")
async def resend_invite(
    email: str,
    user: dict = Depends(require_permission("users:create")),
    settings: GatewaySettings = Depends(_get_settings),
) -> dict:
    resp = await _forward(
        "POST", f"{_auth_base(settings)}/{email}/resend", params={"org_id": user["org_id"]},
    )
    return _relay(resp)


@router.patch("/{username}")
async def update_user(
    username: str,
    body: UpdateUserBody,
    user: dict = Depends(require_permission("users:edit")),
    settings: GatewaySettings = Depends(_get_settings),
) -> dict:
    _guard_escalation(user, body.role, body.permissions)
    payload = {"role": body.role, "permissions": body.permissions, "org_id": user["org_id"]}
    resp = await _forward("PATCH", f"{_auth_base(settings)}/{username}", json=payload)
    return _relay(resp)


@router.delete("/{username}")
async def delete_user(
    username: str,
    user: dict = Depends(require_permission("users:delete")),
    settings: GatewaySettings = Depends(_get_settings),
) -> dict:
    # An admin cannot delete their own account (lockout guard).
    if username == user.get("sub"):
        raise HTTPException(status_code=400, detail="You cannot remove your own account")
    resp = await _forward(
        "DELETE", f"{_auth_base(settings)}/{username}", params={"org_id": user["org_id"]},
    )
    return _relay(resp)
