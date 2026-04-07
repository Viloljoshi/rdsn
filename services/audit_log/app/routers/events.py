"""Internal Audit Log API — append-only event writes and reads.

Endpoints:
    POST /internal/events          — append an audit event
    GET  /internal/events          — paginated read by org_id

No authentication — isolated by the `backend` Docker network (internal: true).
"""

import asyncio
import json
import logging
from typing import Any
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal/events", tags=["audit-internal"])


def _get_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.db_pool


class EventCreateRequest(BaseModel):
    event_type: str
    org_id: str
    alias_id: UUID | None = None
    actor: str | None = None
    outcome: str
    metadata: dict[str, Any] | None = None
    study_instance_uid: str | None = None


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_event(
    body: EventCreateRequest,
    pool: asyncpg.Pool = Depends(_get_pool),
) -> dict:
    """Append an audit event. Append-only — no update or delete."""
    metadata_json = json.dumps(body.metadata) if body.metadata else None

    try:
        async with pool.acquire(timeout=5.0) as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO audit_events
                    (event_type, org_id, alias_id, actor, outcome, metadata)
                VALUES ($1, $2, $3, $4, $5, $6::jsonb)
                RETURNING id, created_at
                """,
                body.event_type,
                body.org_id,
                body.alias_id,
                body.actor,
                body.outcome,
                metadata_json,
                # study_instance_uid is accepted but never persisted — PHI guard
            )
    except asyncio.TimeoutError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable — try again shortly.",
        )

    logger.info(
        "Audit event recorded: id=%s type=%s org=%s outcome=%s",
        row["id"], body.event_type, body.org_id, body.outcome,
    )
    return {"id": row["id"], "created_at": row["created_at"].isoformat()}


@router.get("")
async def list_events(
    org_id: str = Query(..., description="Organisation ID to filter events"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    pool: asyncpg.Pool = Depends(_get_pool),
) -> dict:
    """Return paginated audit events for an org, ordered by created_at DESC."""
    try:
        async with pool.acquire(timeout=5.0) as conn:
            rows = await conn.fetch(
                """
                SELECT id, event_type, org_id, alias_id, actor, outcome,
                       created_at, metadata
                FROM audit_events
                WHERE org_id = $1
                ORDER BY created_at DESC, id DESC
                LIMIT $2 OFFSET $3
                """,
                org_id,
                limit,
                offset,
            )
    except asyncio.TimeoutError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable — try again shortly.",
        )

    events = [
        {
            "id": row["id"],
            "event_type": row["event_type"],
            "org_id": row["org_id"],
            "alias_id": str(row["alias_id"]) if row["alias_id"] else None,
            "actor": row["actor"],
            "outcome": row["outcome"],
            "created_at": row["created_at"].isoformat(),
            "metadata": json.loads(row["metadata"]) if row["metadata"] else None,
        }
        for row in rows
    ]
    return {"events": events, "limit": limit, "offset": offset}
