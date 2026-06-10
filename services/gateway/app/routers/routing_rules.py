"""Routing rule management endpoints.

Endpoints:
    GET    /routing-rules                     — list org rules ordered by priority
    POST   /routing-rules                     — create rule (admin only)
    GET    /routing-rules/{id}                — get one rule
    PATCH  /routing-rules/{id}                — update rule (admin only)
    DELETE /routing-rules/{id}                — delete rule (admin only)
    PATCH  /routing-rules/{id}/priority       — swap priority with another rule (admin only)

Rules are evaluated in ascending priority order (lower number = higher priority).
Conditions are AND-logic: all must match. Supported tags: Modality, BodyPartExamined,
StudyDescription, ReferringPhysicianName, InstitutionName.
"""

import ipaddress
import logging
import urllib.parse

import asyncpg
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import db
from ..config import GatewaySettings
from ..dependencies import get_current_user, require_admin

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/routing-rules", tags=["routing-rules"])

_VALID_CONDITION_TAGS = frozenset({
    "Modality",
    "BodyPartExamined",
    "StudyDescription",
    "ReferringPhysicianName",
    "InstitutionName",
})


# ── Helpers ───────────────────────────────────────────────────────────────────


def _is_ssrf_host(host: str) -> bool:
    """Return True if the host resolves to a private/loopback/internal address."""
    if not host:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except ValueError:
        host_lower = host.lower().rstrip(".")
        if host_lower == "localhost":
            return True
        if "." not in host_lower:
            return True  # single-label hostname
        return False


def _validate_webhook_url(url: str | None) -> str | None:
    """Return an error message if the webhook URL is invalid or unsafe, else None."""
    if url is None:
        return None
    if not url.lower().startswith("https://"):
        return "assurance_alert_webhook must use HTTPS"
    parsed = urllib.parse.urlparse(url)
    if _is_ssrf_host(parsed.hostname or ""):
        return "assurance_alert_webhook must not target a private, loopback, or internal address"
    return None


def _err(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


def _gateway_settings() -> GatewaySettings:
    return GatewaySettings()


def _row_to_rule(row: dict) -> dict:
    return {
        "id": row["id"],
        "org_id": row["org_id"],
        "name": row["name"],
        "priority": row["priority"],
        "destination_id": row["destination_id"],
        "profile_id": row["profile_id"],
        "conditions": row["conditions"],
        "enabled": row["enabled"],
        "assurance_enabled": row["assurance_enabled"],
        "assurance_alert_webhook": row["assurance_alert_webhook"],
        "result_return_enabled": row["result_return_enabled"],
        "result_return_ae_override": row["result_return_ae_override"],
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
    }


def _validate_result_ae_override(
    override: dict | None, *, allow_internal: bool = False
) -> str | None:
    """Return an error message if result_return_ae_override is invalid, else None.

    The override selects how re-identified AI results are delivered back to the
    hospital. Two protocols are supported:
        cstore (default) — requires ae_title / host / port
        dicomweb         — requires endpoint_url (STOW-RS base URL, HTTPS)
    """
    if override is None:
        return None
    protocol = override.get("protocol", "cstore")
    if protocol not in ("cstore", "dicomweb"):
        return "result_return_ae_override.protocol must be 'cstore' or 'dicomweb'"

    if protocol == "dicomweb":
        url = override.get("endpoint_url", "")
        if not url:
            return "result_return_ae_override.endpoint_url is required for dicomweb protocol"
        if not url.lower().startswith("https://"):
            return "result_return_ae_override.endpoint_url must use HTTPS for dicomweb protocol"
        parsed = urllib.parse.urlparse(url)
        if not allow_internal and _is_ssrf_host(parsed.hostname or ""):
            return "result_return_ae_override.endpoint_url must not target a private, loopback, or internal address"
        return None

    # cstore
    ae_title = override.get("ae_title", "")
    if not ae_title or not (1 <= len(ae_title) <= 16) or " " in ae_title:
        return "result_return_ae_override.ae_title must be 1–16 characters with no spaces"
    host = override.get("host", "")
    if not host:
        return "result_return_ae_override.host is required"
    if not allow_internal and _is_ssrf_host(host):
        return "result_return_ae_override.host must not target a private, loopback, or internal address"
    port = override.get("port")
    if port is None or not isinstance(port, int) or not (1 <= port <= 65535):
        return "result_return_ae_override.port must be an integer between 1 and 65535"
    return None


def _validate_conditions(conditions: list) -> str | None:
    """Return an error message if conditions are malformed, or None if valid.

    Modality conditions accept value as a non-empty str (legacy) or a non-empty
    list of non-empty strings (multi-select OR logic). All other tags require a
    non-empty string value.
    """
    if not isinstance(conditions, list):
        return "conditions must be a JSON array"
    for i, c in enumerate(conditions):
        if not isinstance(c, dict):
            return f"conditions[{i}] must be an object with 'tag' and 'value' keys"
        if "tag" not in c or "value" not in c:
            return f"conditions[{i}] must have both 'tag' and 'value' keys"
        if c["tag"] not in _VALID_CONDITION_TAGS:
            return (
                f"conditions[{i}].tag '{c['tag']}' is not supported. "
                f"Valid tags: {', '.join(sorted(_VALID_CONDITION_TAGS))}"
            )
        value = c["value"]
        if c["tag"] == "Modality":
            if isinstance(value, list):
                if len(value) == 0:
                    return f"conditions[{i}].value must be a non-empty list when Modality uses array form"
                for j, v in enumerate(value):
                    if not isinstance(v, str) or not v.strip():
                        return f"conditions[{i}].value[{j}] must be a non-empty string"
            elif not isinstance(value, str) or not value.strip():
                return f"conditions[{i}].value must be a non-empty string or non-empty list of strings for Modality"
        else:
            if not isinstance(value, str) or not value.strip():
                return f"conditions[{i}].value must be a non-empty string for tag '{c['tag']}'"
    return None


# ── Pydantic models ───────────────────────────────────────────────────────────


class RuleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    priority: int = Field(..., ge=1)
    destination_id: int
    profile_id: int | None = None
    conditions: list = Field(default_factory=list)
    enabled: bool = True
    assurance_enabled: bool = False
    assurance_alert_webhook: str | None = None
    result_return_enabled: bool = True
    result_return_ae_override: dict | None = None


class RulePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    priority: int | None = Field(None, ge=1)
    destination_id: int | None = None
    profile_id: int | None = None
    conditions: list | None = None
    enabled: bool | None = None
    assurance_enabled: bool | None = None
    assurance_alert_webhook: str | None = None
    result_return_enabled: bool | None = None
    result_return_ae_override: dict | None = None


class PrioritySwapBody(BaseModel):
    swap_with_id: int


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.get("")
async def list_routing_rules(
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> dict:
    """List all routing rules for the caller's org, ordered by priority."""
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, org_id, name, priority, destination_id, profile_id,
                   conditions, enabled, assurance_enabled, assurance_alert_webhook,
                   result_return_enabled, result_return_ae_override,
                   created_at, updated_at
            FROM routing_rules
            WHERE org_id = $1
            ORDER BY priority ASC
            """,
            org_id,
        )

    return {"routing_rules": [_row_to_rule(dict(r)) for r in rows]}


@router.post("", status_code=201)
async def create_routing_rule(
    body: RuleCreate,
    user: dict = Depends(require_admin),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Create a routing rule (admin only).

    Priority must be unique within the org. Returns 409 on conflict.
    Conditions must reference only supported DICOM tags.
    """
    org_id = user["org_id"]

    cond_err = _validate_conditions(body.conditions)
    if cond_err:
        return JSONResponse(status_code=422, content=_err("invalid_conditions", cond_err))

    webhook_err = _validate_webhook_url(body.assurance_alert_webhook)
    if webhook_err:
        return JSONResponse(status_code=422, content=_err("invalid_webhook_url", webhook_err))

    ae_override_err = _validate_result_ae_override(body.result_return_ae_override, allow_internal=_gateway_settings().allow_internal_destinations)
    if ae_override_err:
        return JSONResponse(status_code=422, content=_err("invalid_result_ae_override", ae_override_err))

    # Verify destination belongs to the same org
    async with pool.acquire() as conn:
        dest_row = await conn.fetchrow(
            "SELECT id FROM ai_destinations WHERE id = $1 AND org_id = $2",
            body.destination_id, org_id,
        )

    if dest_row is None:
        return JSONResponse(
            status_code=422,
            content=_err("invalid_destination", "Destination not found in this org"),
        )

    if body.profile_id is not None:
        async with pool.acquire() as conn:
            prof_row = await conn.fetchrow(
                "SELECT id FROM anon_profiles WHERE id = $1 AND (org_id = $2 OR org_id IS NULL)",
                body.profile_id, org_id,
            )
        if prof_row is None:
            return JSONResponse(
                status_code=422,
                content=_err("invalid_profile", "Profile not found"),
            )

    try:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO routing_rules (
                    org_id, name, priority, destination_id, profile_id, conditions, enabled,
                    assurance_enabled, assurance_alert_webhook,
                    result_return_enabled, result_return_ae_override
                )
                VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8, $9, $10, $11::jsonb)
                RETURNING id, org_id, name, priority, destination_id, profile_id,
                          conditions, enabled, assurance_enabled, assurance_alert_webhook,
                          result_return_enabled, result_return_ae_override,
                          created_at, updated_at
                """,
                org_id, body.name, body.priority, body.destination_id,
                body.profile_id, body.conditions, body.enabled,
                body.assurance_enabled, body.assurance_alert_webhook,
                body.result_return_enabled,
                body.result_return_ae_override,
            )
    except asyncpg.UniqueViolationError:
        return JSONResponse(
            status_code=409,
            content=_err("priority_conflict", f"A rule with priority {body.priority} already exists in this org"),
        )

    logger.info("Created routing_rule id=%d org=%s priority=%d", row["id"], org_id, body.priority)
    return JSONResponse(status_code=201, content=_row_to_rule(dict(row)))


@router.get("/{rule_id}")
async def get_routing_rule(
    rule_id: int,
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Return one routing rule."""
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, org_id, name, priority, destination_id, profile_id,
                   conditions, enabled, assurance_enabled, assurance_alert_webhook,
                   result_return_enabled, result_return_ae_override,
                   created_at, updated_at
            FROM routing_rules
            WHERE id = $1 AND org_id = $2
            """,
            rule_id, org_id,
        )

    if row is None:
        return JSONResponse(status_code=404, content=_err("not_found", "Routing rule not found"))

    return JSONResponse(content=_row_to_rule(dict(row)))


@router.patch("/{rule_id}")
async def update_routing_rule(
    rule_id: int,
    body: RulePatch,
    user: dict = Depends(require_admin),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Update a routing rule (admin only). Only supplied fields are changed."""
    org_id = user["org_id"]

    if body.conditions is not None:
        cond_err = _validate_conditions(body.conditions)
        if cond_err:
            return JSONResponse(status_code=422, content=_err("invalid_conditions", cond_err))

    if body.assurance_alert_webhook is not None:
        webhook_err = _validate_webhook_url(body.assurance_alert_webhook)
        if webhook_err:
            return JSONResponse(status_code=422, content=_err("invalid_webhook_url", webhook_err))

    if "result_return_ae_override" in body.model_fields_set and body.result_return_ae_override is not None:
        ae_override_err = _validate_result_ae_override(body.result_return_ae_override, allow_internal=_gateway_settings().allow_internal_destinations)
        if ae_override_err:
            return JSONResponse(status_code=422, content=_err("invalid_result_ae_override", ae_override_err))

    async with pool.acquire() as conn:
        existing = await conn.fetchrow(
            "SELECT id FROM routing_rules WHERE id = $1 AND org_id = $2",
            rule_id, org_id,
        )

    if existing is None:
        return JSONResponse(status_code=404, content=_err("not_found", "Routing rule not found"))

    if body.destination_id is not None:
        async with pool.acquire() as conn:
            dest_row = await conn.fetchrow(
                "SELECT id FROM ai_destinations WHERE id = $1 AND org_id = $2",
                body.destination_id, org_id,
            )
        if dest_row is None:
            return JSONResponse(
                status_code=422,
                content=_err("invalid_destination", "Destination not found in this org"),
            )

    if body.profile_id is not None:
        async with pool.acquire() as conn:
            prof_row = await conn.fetchrow(
                "SELECT id FROM anon_profiles WHERE id = $1 AND (org_id = $2 OR org_id IS NULL)",
                body.profile_id, org_id,
            )
        if prof_row is None:
            return JSONResponse(
                status_code=422,
                content=_err("invalid_profile", "Profile not found"),
            )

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
    if body.priority is not None:
        _add("priority", body.priority)
    if body.destination_id is not None:
        _add("destination_id", body.destination_id)
    if body.profile_id is not None:
        _add("profile_id", body.profile_id)
    if body.conditions is not None:
        _add("conditions", body.conditions, "::jsonb")
    if body.enabled is not None:
        _add("enabled", body.enabled)
    if body.assurance_enabled is not None:
        _add("assurance_enabled", body.assurance_enabled)
    if body.assurance_alert_webhook is not None:
        _add("assurance_alert_webhook", body.assurance_alert_webhook)
    if body.result_return_enabled is not None:
        _add("result_return_enabled", body.result_return_enabled)
    if "result_return_ae_override" in body.model_fields_set:
        _add(
            "result_return_ae_override",
            body.result_return_ae_override,
            "::jsonb",
        )

    if not updates:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT id, org_id, name, priority, destination_id, profile_id,
                       conditions, enabled, assurance_enabled, assurance_alert_webhook,
                       result_return_enabled, result_return_ae_override,
                       created_at, updated_at
                FROM routing_rules WHERE id = $1 AND org_id = $2
                """,
                rule_id, org_id,
            )
        return JSONResponse(content=_row_to_rule(dict(row)))

    set_clause = ", ".join(updates)
    params += [rule_id, org_id]
    id_param = param_idx
    org_param = param_idx + 1

    try:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                f"""
                UPDATE routing_rules
                SET {set_clause}, updated_at = now()
                WHERE id = ${id_param} AND org_id = ${org_param}
                RETURNING id, org_id, name, priority, destination_id, profile_id,
                          conditions, enabled, assurance_enabled, assurance_alert_webhook,
                          result_return_enabled, result_return_ae_override,
                          created_at, updated_at
                """,
                *params,
            )
    except asyncpg.UniqueViolationError:
        return JSONResponse(
            status_code=409,
            content=_err("priority_conflict", f"A rule with priority {body.priority} already exists in this org"),
        )

    logger.info("Updated routing_rule id=%d org=%s", rule_id, org_id)
    return JSONResponse(content=_row_to_rule(dict(row)))


@router.delete("/{rule_id}", status_code=204)
async def delete_routing_rule(
    rule_id: int,
    user: dict = Depends(require_admin),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Delete a routing rule (admin only)."""
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        result = await conn.execute(
            "DELETE FROM routing_rules WHERE id = $1 AND org_id = $2",
            rule_id, org_id,
        )

    if int(result.split()[-1]) == 0:
        return JSONResponse(status_code=404, content=_err("not_found", "Routing rule not found"))

    logger.info("Deleted routing_rule id=%d org=%s", rule_id, org_id)
    return JSONResponse(status_code=204, content=None)


@router.patch("/{rule_id}/priority")
async def swap_priority(
    rule_id: int,
    body: PrioritySwapBody,
    user: dict = Depends(require_admin),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Swap priorities between two routing rules (admin only).

    Both rules must belong to the caller's org. The operation is atomic.
    """
    org_id = user["org_id"]

    if body.swap_with_id == rule_id:
        return JSONResponse(
            status_code=422,
            content=_err("same_rule", "Cannot swap a rule's priority with itself"),
        )

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, priority FROM routing_rules
            WHERE id = ANY($1) AND org_id = $2
            """,
            [rule_id, body.swap_with_id], org_id,
        )

    if len(rows) != 2:
        return JSONResponse(status_code=404, content=_err("not_found", "One or both rules not found"))

    a, b = rows[0], rows[1]
    # Use a temporary priority to avoid the unique constraint during swap
    tmp_priority = -1

    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "UPDATE routing_rules SET priority = $1 WHERE id = $2",
                tmp_priority, a["id"],
            )
            await conn.execute(
                "UPDATE routing_rules SET priority = $1 WHERE id = $2",
                a["priority"], b["id"],
            )
            await conn.execute(
                "UPDATE routing_rules SET priority = $1 WHERE id = $2",
                b["priority"], a["id"],
            )

    logger.info(
        "Swapped priorities for routing_rules %d (%d↔%d) org=%s",
        rule_id, a["priority"], b["priority"], org_id,
    )
    return JSONResponse(content={"message": "priorities swapped", "rule_a": rule_id, "rule_b": body.swap_with_id})
