"""Gateway audit proxy — /audit-events → internal Audit Log service.

PHI guard: `study_instance_uid` is stripped from every event before responding.
StudyInstanceUID is PHI-correlatable and must never appear in any client-facing response.
"""

import logging
from functools import lru_cache

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status

from ..config import GatewaySettings
from ..dependencies import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(tags=["audit"])

_PHI_FIELDS = frozenset({"study_instance_uid"})


@lru_cache(maxsize=1)
def _settings() -> GatewaySettings:
    return GatewaySettings()


def _strip_phi(event: dict) -> dict:
    return {k: v for k, v in event.items() if k not in _PHI_FIELDS}


@router.get("/audit-events")
async def list_audit_events(
    user: dict = Depends(get_current_user),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict:
    """Proxy audit events to the caller's org (from JWT). Strips PHI fields."""
    settings = _settings()
    audit_log_url = settings.audit_log_url
    org_id = user["org_id"]

    try:
        async with httpx.AsyncClient(base_url=audit_log_url, timeout=10.0) as client:
            resp = await client.get(
                "/internal/events",
                params={"org_id": org_id, "limit": limit, "offset": offset},
            )
            resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Audit service error: {exc.response.status_code}",
        ) from exc
    except httpx.TransportError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Audit service unreachable.",
        ) from exc

    data = resp.json()
    return {
        "events": [_strip_phi(e) for e in data.get("events", [])],
        "limit": data.get("limit", limit),
        "offset": data.get("offset", offset),
    }


@router.get("/audit-events/incidents")
async def list_audit_incidents(
    user: dict = Depends(get_current_user),
    event_types: list[str] = Query(default=[]),
    from_ts: str | None = Query(default=None),
    to_ts: str | None = Query(default=None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict:
    """Proxy incident-filtered audit events. Strips PHI fields.

    Forwards to the audit-log service's /internal/incidents endpoint which
    restricts results to auth_failed, forwarding_failed, and validation_failed
    event types.
    """
    settings = _settings()
    audit_log_url = settings.audit_log_url
    org_id = user["org_id"]

    params: dict = {"org_id": org_id, "limit": limit, "offset": offset}
    if from_ts:
        params["from_ts"] = from_ts
    if to_ts:
        params["to_ts"] = to_ts

    # httpx requires list params to be passed as a list of tuples for repeated keys
    param_list = [(k, v) for k, v in params.items()]
    for et in event_types:
        param_list.append(("event_types", et))

    try:
        async with httpx.AsyncClient(base_url=audit_log_url, timeout=10.0) as client:
            resp = await client.get("/internal/events/incidents", params=param_list)
            resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Audit service error: {exc.response.status_code}",
        ) from exc
    except httpx.TransportError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Audit service unreachable.",
        ) from exc

    data = resp.json()
    return {
        "events": [_strip_phi(e) for e in data.get("events", [])],
        "limit": data.get("limit", limit),
        "offset": data.get("offset", offset),
    }
