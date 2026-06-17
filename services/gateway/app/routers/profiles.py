"""Anonymization profile management endpoints.

Endpoints:
    GET    /profiles                    — list profiles visible to the org (presets + org-scoped)
    GET    /profiles/{id}               — get one profile
    POST   /profiles/clone/{source_id}  — clone a profile (admin only)
    PATCH  /profiles/{id}               — update a non-preset profile (admin only)
    DELETE /profiles/{id}               — delete a non-preset profile (admin only)

Preset profiles (is_preset=true) are read-only and shared across all orgs.
Admins can clone a preset to create an editable org-scoped copy.
"""

import json
import logging
import re

import asyncpg
import yaml
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from .. import db
from ..dependencies import get_current_user, require_permission

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/profiles", tags=["profiles"])

_VALID_BASE_PROFILES = frozenset({"strict", "ai_friendly", "research"})
_VALID_ACTIONS = frozenset({"keep", "remove", "replace", "offset"})


# ── Helpers ───────────────────────────────────────────────────────────────────


def _err(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


def _safe_filename(name: str) -> str:
    """Slugify a profile name for use in a Content-Disposition filename.

    Falls back to 'profile' if the name has no filename-safe characters.
    """
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-").lower()
    return slug or "profile"


def _profile_to_export(row: dict) -> dict:
    """Build the portable, downloadable profile definition from a DB row.

    Excludes DB-internal columns (id, org_id, timestamps, is_preset) — the
    export is the rule definition itself, not the stored record.
    """
    return {
        "name": row["name"],
        "description": row["description"],
        "base_profile": row["base_profile"],
        "tag_actions": row["tag_actions"] or {},
    }


def _row_to_profile(row: dict) -> dict:
    return {
        "id": row["id"],
        "org_id": row["org_id"],
        "name": row["name"],
        "description": row["description"],
        "base_profile": row["base_profile"],
        "tag_actions": row["tag_actions"],
        "is_preset": row["is_preset"],
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
    }


def _validate_tag_actions(tag_actions: dict) -> str | None:
    """Return an error message if tag_actions are malformed, or None if valid.

    Keys must be 8-character lowercase hex DICOM tag addresses (GGGGEEEE).
    Values must be one of: keep, remove, replace, offset.
    """
    if not isinstance(tag_actions, dict):
        return "tag_actions must be a JSON object"
    for k, v in tag_actions.items():
        if not isinstance(k, str) or len(k) != 8:
            return f"tag_actions key '{k}' must be an 8-character hex tag address (e.g. '00100010')"
        try:
            int(k, 16)
        except ValueError:
            return f"tag_actions key '{k}' is not a valid hex string"
        if v not in _VALID_ACTIONS:
            return f"tag_actions['{k}']: '{v}' is not a valid action. Use: {', '.join(sorted(_VALID_ACTIONS))}"
    return None


# ── Pydantic models ───────────────────────────────────────────────────────────


class ProfileClone(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = None


class ProfilePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = None
    base_profile: str | None = None
    tag_actions: dict | None = None


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.get("")
async def list_profiles(
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> dict:
    """List all profiles visible to the caller's org.

    Returns built-in presets (org_id IS NULL) and org-scoped profiles.
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, org_id, name, description, base_profile, tag_actions, is_preset,
                   created_at, updated_at
            FROM anon_profiles
            WHERE org_id = $1 OR org_id IS NULL
            ORDER BY is_preset DESC, name ASC
            """,
            org_id,
        )

    return {"profiles": [_row_to_profile(dict(r)) for r in rows]}


@router.get("/{profile_id}/export")
async def export_profile(
    profile_id: int,
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> Response:
    """Download a profile as a YAML anonymisation configuration file.

    Both presets and org-scoped profiles are exportable. The returned document
    is the portable profile definition (name, description, base_profile,
    tag_actions) — DB-internal fields are omitted.
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT name, description, base_profile, tag_actions
            FROM anon_profiles
            WHERE id = $1 AND (org_id = $2 OR org_id IS NULL)
            """,
            profile_id, org_id,
        )

    if row is None:
        return JSONResponse(status_code=404, content=_err("not_found", "Profile not found"))

    body = yaml.safe_dump(
        _profile_to_export(dict(row)),
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    )
    filename = f"{_safe_filename(row['name'])}.yaml"
    return Response(
        content=body,
        media_type="application/yaml",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{profile_id}")
async def get_profile(
    profile_id: int,
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Return one profile. Both presets and org-scoped profiles are accessible."""
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, org_id, name, description, base_profile, tag_actions, is_preset,
                   created_at, updated_at
            FROM anon_profiles
            WHERE id = $1 AND (org_id = $2 OR org_id IS NULL)
            """,
            profile_id, org_id,
        )

    if row is None:
        return JSONResponse(status_code=404, content=_err("not_found", "Profile not found"))

    return JSONResponse(content=_row_to_profile(dict(row)))


@router.post("/clone/{source_id}", status_code=201)
async def clone_profile(
    source_id: int,
    body: ProfileClone,
    user: dict = Depends(require_permission("profiles:create")),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Clone a profile into an editable org-scoped copy (admin only).

    The source can be any preset or an existing org-scoped profile accessible
    to the caller's org. The resulting clone has is_preset=false and can be
    freely edited or deleted.
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        source = await conn.fetchrow(
            """
            SELECT id, base_profile, tag_actions
            FROM anon_profiles
            WHERE id = $1 AND (org_id = $2 OR org_id IS NULL)
            """,
            source_id, org_id,
        )

    if source is None:
        return JSONResponse(status_code=404, content=_err("not_found", "Source profile not found"))

    description = body.description or f"Cloned from profile {source_id}"

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO anon_profiles (org_id, name, description, base_profile, tag_actions, is_preset)
            VALUES ($1, $2, $3, $4, $5::jsonb, FALSE)
            RETURNING id, org_id, name, description, base_profile, tag_actions, is_preset,
                      created_at, updated_at
            """,
            org_id, body.name, description,
            source["base_profile"], source["tag_actions"],
        )

    logger.info(
        "Cloned profile %d → new id=%d org=%s name=%r",
        source_id, row["id"], org_id, body.name,
    )
    return JSONResponse(status_code=201, content=_row_to_profile(dict(row)))


@router.patch("/{profile_id}")
async def update_profile(
    profile_id: int,
    body: ProfilePatch,
    user: dict = Depends(require_permission("profiles:edit")),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Update an org-scoped profile (admin only). Presets cannot be modified."""
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        existing = await conn.fetchrow(
            "SELECT id, is_preset, org_id FROM anon_profiles WHERE id = $1 AND (org_id = $2 OR org_id IS NULL)",
            profile_id, org_id,
        )

    if existing is None:
        return JSONResponse(status_code=404, content=_err("not_found", "Profile not found"))

    if existing["is_preset"]:
        return JSONResponse(
            status_code=403,
            content=_err("preset_readonly", "Built-in preset profiles are read-only. Clone the profile first."),
        )

    if body.base_profile is not None and body.base_profile not in _VALID_BASE_PROFILES:
        return JSONResponse(
            status_code=422,
            content=_err("invalid_base_profile", f"base_profile must be one of: {', '.join(sorted(_VALID_BASE_PROFILES))}"),
        )

    if body.tag_actions is not None:
        tag_err = _validate_tag_actions(body.tag_actions)
        if tag_err:
            return JSONResponse(status_code=422, content=_err("invalid_tag_actions", tag_err))

    updates: list[str] = []
    params: list = []
    param_idx = 1

    def _add(col: str, val, cast: str = "") -> None:
        nonlocal param_idx
        updates.append(f"{col} = ${param_idx}{cast}")
        params.append(val)
        param_idx += 1

    if body.name is not None:
        _add("name", body.name)
    if body.description is not None:
        _add("description", body.description)
    if body.base_profile is not None:
        _add("base_profile", body.base_profile)
    if body.tag_actions is not None:
        _add("tag_actions", json.dumps(body.tag_actions), "::jsonb")

    if not updates:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT id, org_id, name, description, base_profile, tag_actions, is_preset,
                       created_at, updated_at
                FROM anon_profiles WHERE id = $1
                """,
                profile_id,
            )
        return JSONResponse(content=_row_to_profile(dict(row)))

    set_clause = ", ".join(updates)
    params.append(profile_id)
    id_param = param_idx

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"""
            UPDATE anon_profiles
            SET {set_clause}, updated_at = now()
            WHERE id = ${id_param}
            RETURNING id, org_id, name, description, base_profile, tag_actions, is_preset,
                      created_at, updated_at
            """,
            *params,
        )

    logger.info("Updated profile id=%d org=%s", profile_id, org_id)
    return JSONResponse(content=_row_to_profile(dict(row)))


@router.delete("/{profile_id}", status_code=204)
async def delete_profile(
    profile_id: int,
    user: dict = Depends(require_permission("profiles:delete")),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Delete an org-scoped profile (admin only). Presets cannot be deleted."""
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        existing = await conn.fetchrow(
            "SELECT id, is_preset FROM anon_profiles WHERE id = $1 AND org_id = $2",
            profile_id, org_id,
        )

    if existing is None:
        return JSONResponse(status_code=404, content=_err("not_found", "Profile not found"))

    if existing["is_preset"]:
        return JSONResponse(
            status_code=403,
            content=_err("preset_readonly", "Built-in preset profiles cannot be deleted."),
        )

    async with pool.acquire() as conn:
        result = await conn.execute(
            "DELETE FROM anon_profiles WHERE id = $1 AND org_id = $2 AND is_preset = FALSE",
            profile_id, org_id,
        )

    if int(result.split()[-1]) == 0:
        return JSONResponse(status_code=404, content=_err("not_found", "Profile not found"))

    logger.info("Deleted profile id=%d org=%s", profile_id, org_id)
    return JSONResponse(status_code=204, content=None)
