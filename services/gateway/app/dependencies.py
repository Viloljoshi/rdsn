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

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer

from .config import GatewaySettings

_oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/token")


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


def user_has_permission(user: dict, scope: str) -> bool:
    """True if the user is admin (all permissions) or holds the given scope."""
    if user.get("role") == "admin":
        return True
    return scope in (user.get("permissions") or [])


def require_permission(scope: str):
    """Build a dependency that requires a specific granular permission.

    Admin role implies all permissions. View access is not gated — only the
    mutating endpoints carry these dependencies.
    """

    def _dep(user: dict = Depends(get_current_user)) -> dict:
        if not user_has_permission(user, scope):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission '{scope}' required",
            )
        return user

    return _dep


_USER_MGMT_SCOPES = ("users:create", "users:edit", "users:delete")


def require_user_management(user: dict = Depends(get_current_user)) -> dict:
    """Allow listing users if the caller can manage users in any way (or is admin)."""
    if user.get("role") == "admin" or any(
        s in (user.get("permissions") or []) for s in _USER_MGMT_SCOPES
    ):
        return user
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="User management permission required",
    )


def require_demo_mode(settings: GatewaySettings = Depends(_get_settings)) -> None:
    """Dependency that 404s when DEMO_MODE is not enabled.

    Routes behind this dependency are indistinguishable from nonexistent routes
    in production, preserving the principle that demo tooling is unreachable
    unless explicitly enabled.
    """
    if not settings.demo_mode:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
