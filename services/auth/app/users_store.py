"""User persistence + password hashing for the auth service.

The single source of truth for accounts is the `users` table in the
alias_ledger DB. This module owns all reads/writes plus password hashing
(pwdlib / argon2). Default accounts (admin, readonly) are seeded from env
hashes on startup so existing credentials keep working after the migration.
"""

import logging
import secrets
from datetime import datetime, timedelta, timezone

import asyncpg
from pwdlib import PasswordHash

logger = logging.getLogger(__name__)

password_hash = PasswordHash.recommended()

VALID_ROLES = frozenset({"admin", "readonly"})

# Canonical set of granular, per-action permissions. View access is implicit for
# every authenticated user — these gate mutating operations only. Keep in sync
# with the gateway's enforcement and the dashboard's lib/permissions.ts.
PERMISSIONS = frozenset({
    "studies:deliver",
    "studies:restore",
    "studies:review",
    "destinations:create",
    "destinations:edit",
    "destinations:delete",
    "profiles:create",
    "profiles:edit",
    "profiles:delete",
    "routing:create",
    "routing:edit",
    "routing:delete",
    "config:edit",
    "users:create",
    "users:edit",
    "users:delete",
})

# Username of the bootstrap superuser, which can never be deleted (lockout guard).
PROTECTED_USERNAME = "admin"


def hash_password(plain: str) -> str:
    return password_hash.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return password_hash.verify(plain, hashed)
    except Exception as exc:  # corrupted/invalid hash string
        logger.warning("Password verification raised", exc_info=exc)
        return False


async def ensure_schema(pool: asyncpg.Pool) -> None:
    """Create the users table if it does not exist (idempotent).

    Mirrors migration 008 so a fresh deploy works even before the migration
    script is applied manually to an existing volume.
    """
    await pool.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id            BIGSERIAL PRIMARY KEY,
            username      TEXT        NOT NULL,
            org_id        TEXT        NOT NULL,
            password_hash TEXT        NOT NULL,
            role          TEXT        NOT NULL DEFAULT 'readonly'
                                      CHECK (role IN ('admin', 'readonly')),
            is_active     BOOLEAN     NOT NULL DEFAULT TRUE,
            created_by    TEXT,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            permissions   TEXT[]      NOT NULL DEFAULT '{}',
            CONSTRAINT users_org_username_key UNIQUE (org_id, username)
        );
        """
    )
    # Add columns on pre-existing tables (idempotent — mirrors migrations 009/010).
    await pool.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS permissions TEXT[] NOT NULL DEFAULT '{}';"
    )
    await pool.execute(
        """
        ALTER TABLE users
          ADD COLUMN IF NOT EXISTS email             TEXT,
          ADD COLUMN IF NOT EXISTS display_name      TEXT,
          ADD COLUMN IF NOT EXISTS status            TEXT NOT NULL DEFAULT 'active',
          ADD COLUMN IF NOT EXISTS invite_token      TEXT,
          ADD COLUMN IF NOT EXISTS invite_expires_at TIMESTAMPTZ;
        """
    )
    await pool.execute("ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL;")
    await pool.execute("CREATE INDEX IF NOT EXISTS idx_users_org_id ON users (org_id);")
    await pool.execute("CREATE INDEX IF NOT EXISTS idx_users_invite_token ON users (invite_token);")
    await pool.execute("CREATE INDEX IF NOT EXISTS idx_users_email ON users (email);")


async def seed_default_users(
    pool: asyncpg.Pool,
    org_id: str,
    admin_hash: str,
    readonly_hash: str,
) -> None:
    """Insert the built-in admin/readonly accounts if they don't already exist.

    Uses the pre-computed hashes from env (already argon2 strings). ON CONFLICT
    DO NOTHING makes this safe to run on every startup.
    """
    defaults = [
        ("admin", "admin@radiantshield.local", admin_hash, "admin"),
        ("readonly", "readonly@radiantshield.local", readonly_hash, "readonly"),
    ]
    for username, email, pw_hash, role in defaults:
        if not pw_hash:
            continue
        await pool.execute(
            """
            INSERT INTO users (username, org_id, email, password_hash, role, status, created_by)
            VALUES ($1, $2, $3, $4, $5, 'active', 'system')
            ON CONFLICT (org_id, username) DO NOTHING
            """,
            username, org_id, email, pw_hash, role,
        )
        # Ensure legacy rows have an email for email-based login.
        await pool.execute(
            "UPDATE users SET email = $3 WHERE org_id = $1 AND username = $2 AND (email IS NULL OR email = '')",
            org_id, username, email,
        )


def _normalise_permissions(role: str, permissions: list[str] | None) -> list[str]:
    """Admin implies all permissions; otherwise keep only valid known scopes."""
    if role == "admin":
        return sorted(PERMISSIONS)
    return sorted({p for p in (permissions or []) if p in PERMISSIONS})


async def get_user(pool: asyncpg.Pool, org_id: str, identifier: str) -> dict | None:
    """Look up a user by login identifier (email or legacy username)."""
    row = await pool.fetchrow(
        """
        SELECT username, email, org_id, password_hash, role, is_active, status, permissions
        FROM users WHERE org_id = $1 AND (email = $2 OR username = $2)
        """,
        org_id, identifier,
    )
    if not row:
        return None
    user = dict(row)
    if user["role"] == "admin":
        user["permissions"] = sorted(PERMISSIONS)
    else:
        user["permissions"] = list(user.get("permissions") or [])
    return user


async def list_users(pool: asyncpg.Pool, org_id: str) -> list[dict]:
    rows = await pool.fetch(
        """
        SELECT id, username, email, display_name, role, org_id, is_active, status,
               created_by, created_at, permissions, invite_expires_at
        FROM users WHERE org_id = $1
        ORDER BY created_at ASC, username ASC
        """,
        org_id,
    )
    out = []
    for r in rows:
        u = dict(r)
        u["permissions"] = sorted(PERMISSIONS) if u["role"] == "admin" else list(u.get("permissions") or [])
        out.append(u)
    return out


def _now() -> datetime:
    return datetime.now(tz=timezone.utc)


async def create_invite(
    pool: asyncpg.Pool,
    org_id: str,
    email: str,
    display_name: str | None,
    role: str,
    permissions: list[str] | None,
    created_by: str,
    ttl_hours: int,
) -> tuple[dict, str]:
    """Create a pending (passwordless) user with an invite token.

    Returns (user_row, raw_token). Raises asyncpg.UniqueViolationError on dup.
    The username equals the email so email-login works uniformly.
    """
    token = secrets.token_urlsafe(32)
    expires = _now() + timedelta(hours=ttl_hours)
    perms = _normalise_permissions(role, permissions)
    row = await pool.fetchrow(
        """
        INSERT INTO users
            (username, email, display_name, org_id, password_hash, role, status,
             permissions, created_by, invite_token, invite_expires_at)
        VALUES ($1, $1, $2, $3, NULL, $4, 'pending', $5, $6, $7, $8)
        RETURNING id, username, email, display_name, role, org_id, status,
                  permissions, created_by, created_at, invite_expires_at
        """,
        email, display_name, org_id, role, perms, created_by, token, expires,
    )
    return dict(row), token


async def regenerate_invite(
    pool: asyncpg.Pool, org_id: str, email: str, ttl_hours: int,
) -> tuple[dict, str] | None:
    """Issue a fresh invite token for an existing pending user (resend)."""
    token = secrets.token_urlsafe(32)
    expires = _now() + timedelta(hours=ttl_hours)
    row = await pool.fetchrow(
        """
        UPDATE users SET invite_token = $3, invite_expires_at = $4
        WHERE org_id = $1 AND (email = $2 OR username = $2) AND status = 'pending'
        RETURNING id, username, email, display_name, role, org_id, status,
                  permissions, created_by, created_at, invite_expires_at
        """,
        org_id, email, token, expires,
    )
    return (dict(row), token) if row else None


async def get_invite(pool: asyncpg.Pool, token: str) -> dict | None:
    """Return the pending user for a valid, unexpired token, else None."""
    row = await pool.fetchrow(
        """
        SELECT username, email, display_name, org_id, status, invite_expires_at
        FROM users WHERE invite_token = $1 AND status = 'pending'
        """,
        token,
    )
    if not row:
        return None
    user = dict(row)
    expires = user.get("invite_expires_at")
    if expires and expires < _now():
        return None
    return user


async def accept_invite(pool: asyncpg.Pool, token: str, plain_password: str) -> dict | None:
    """Set the password and activate the account for a valid token."""
    pending = await get_invite(pool, token)
    if pending is None:
        return None
    pw_hash = hash_password(plain_password)
    row = await pool.fetchrow(
        """
        UPDATE users
        SET password_hash = $2, status = 'active', invite_token = NULL, invite_expires_at = NULL
        WHERE invite_token = $1 AND status = 'pending'
        RETURNING username, email, role, org_id
        """,
        token, pw_hash,
    )
    return dict(row) if row else None


async def create_user(
    pool: asyncpg.Pool,
    org_id: str,
    username: str,
    plain_password: str,
    role: str,
    created_by: str,
    permissions: list[str] | None = None,
) -> dict:
    """Insert a new user. Raises asyncpg.UniqueViolationError on duplicate."""
    pw_hash = hash_password(plain_password)
    perms = _normalise_permissions(role, permissions)
    row = await pool.fetchrow(
        """
        INSERT INTO users (username, org_id, password_hash, role, created_by, permissions)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING id, username, role, org_id, is_active, created_by, created_at, permissions
        """,
        username, org_id, pw_hash, role, created_by, perms,
    )
    return dict(row)


async def update_user(
    pool: asyncpg.Pool,
    org_id: str,
    username: str,
    role: str,
    permissions: list[str] | None,
) -> dict | None:
    """Update a user's role and permissions. Returns the updated row or None."""
    perms = _normalise_permissions(role, permissions)
    row = await pool.fetchrow(
        """
        UPDATE users SET role = $3, permissions = $4
        WHERE org_id = $1 AND (username = $2 OR email = $2)
        RETURNING id, username, email, display_name, role, org_id, is_active, status,
                  created_by, created_at, permissions, invite_expires_at
        """,
        org_id, username, role, perms,
    )
    return dict(row) if row else None


async def delete_user(pool: asyncpg.Pool, org_id: str, username: str) -> bool:
    """Delete a user. Returns True if a row was removed."""
    result = await pool.execute(
        "DELETE FROM users WHERE org_id = $1 AND (username = $2 OR email = $2)",
        org_id, username,
    )
    # asyncpg returns a status string like "DELETE 1"
    return result.endswith("1")
