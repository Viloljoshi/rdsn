"""Auth router — POST /auth/token (demo-scoped JWT issuance).

Only two users exist: admin and readonly. Both belong to org_id="demo-org".
Password hashes are loaded from env vars (never hardcoded in source).
"""

import logging
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from pwdlib import PasswordHash

logger = logging.getLogger(__name__)

from ..config import AuthSettings

router = APIRouter()

_password_hash = PasswordHash.recommended()


def _get_settings() -> AuthSettings:
    return AuthSettings()


_USERS: dict[str, dict] | None = None


def _get_users() -> dict[str, dict]:
    global _USERS
    if _USERS is None:
        _USERS = _build_users(_get_settings())
    return _USERS


def _build_users(settings: AuthSettings) -> dict[str, dict]:
    """Build the in-memory user table from settings.

    Returns a dict keyed by username. Each value has role, org_id, and
    password_hash (already hashed via pwdlib at startup — not plain text).
    """
    return {
        "admin": {
            "role": "admin",
            "org_id": settings.demo_org_id,
            "password_hash": settings.auth_admin_password_hash,
        },
        "readonly": {
            "role": "readonly",
            "org_id": settings.demo_org_id,
            "password_hash": settings.auth_readonly_password_hash,
        },
    }


def _issue_token(username: str, user: dict, settings: AuthSettings) -> str:
    """Sign and return a JWT for the given user."""
    now = datetime.now(tz=timezone.utc)
    payload = {
        "sub": username,
        "org_id": user["org_id"],
        "role": user["role"],
        "iat": now,
        "exp": now + timedelta(minutes=settings.token_expire_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


@router.post("/auth/token")
def login(
    form: OAuth2PasswordRequestForm = Depends(),
    settings: AuthSettings = Depends(_get_settings),
):
    """Issue a JWT for demo users admin or readonly.

    Accepts application/x-www-form-urlencoded with username + password fields
    (standard OAuth2 password flow — compatible with OpenAPI UI and curl).
    """
    users = _get_users()
    user = users.get(form.username)

    # Constant-time failure path — always verify hash even on unknown user
    # to prevent username enumeration via timing.
    dummy_hash = settings.auth_admin_password_hash or "$argon2id$v=19$m=65536,t=2,p=1$dummy"
    hash_to_verify = user["password_hash"] if user else dummy_hash

    try:
        valid = _password_hash.verify(form.password, hash_to_verify)
    except Exception as exc:
        # Hash string is invalid (e.g. corrupted env var). Log and deny — do
        # not surface the exception detail to the caller.
        logger.warning("Password verification raised unexpected error", exc_info=exc)
        valid = False

    if not user or not valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = _issue_token(form.username, user, settings)
    return {
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": settings.token_expire_minutes * 60,
    }
