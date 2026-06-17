"""Review workflow endpoints for burned-in PHI detection (Unit 6).

Studies with high-risk modalities (US, SC, NM) are held at pending_review
after anonymization. Admins approve or reject them from this endpoint.

Endpoints:
    GET  /review                          — list pending_review studies (any authenticated user)
    POST /review/{alias_id}/approve       — approve → forwarding + enqueue forward_jobs (admin only)
    POST /review/{alias_id}/reject        — reject → blocked (admin only)
"""

import json
import logging

import asyncpg
import redis
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from shared.queue_names import FORWARD_JOBS
from shared.study_status import StudyStatus

from .. import db, redis_client
from ..dependencies import get_current_user, require_permission

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/review", tags=["review"])


def _err(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


# ── List pending_review studies ───────────────────────────────────────────────


@router.get("", status_code=200)
async def list_pending_review(
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
):
    """Return all studies with status=pending_review for the caller's org.

    Includes matched rule name and destination name for context.
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT
                s.alias_id,
                s.modality,
                s.study_description,
                s.updated_at,
                r.name AS rule_name,
                d.name AS destination_name
            FROM studies s
            LEFT JOIN routing_rules r ON r.id = s.matched_rule_id
            LEFT JOIN ai_destinations d ON d.id = s.matched_destination_id
            WHERE s.org_id = $1 AND s.status = $2
            ORDER BY s.updated_at DESC
            """,
            org_id,
            StudyStatus.pending_review,
        )

    studies = [
        {
            "alias_id": str(row["alias_id"]),
            "modality": row["modality"],
            "study_description": row["study_description"],
            "rule_name": row["rule_name"],
            "destination_name": row["destination_name"],
            "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
        }
        for row in rows
    ]
    return {"studies": studies}


# ── Approve ───────────────────────────────────────────────────────────────────


@router.post("/{alias_id}/approve", status_code=200)
async def approve_review(
    alias_id: str,
    user: dict = Depends(require_permission("studies:review")),
    pool: asyncpg.Pool = Depends(db.get_pool),
    rdb: redis.Redis = Depends(redis_client.get_client),
):
    """Approve a pending_review study: transition to forwarding and enqueue forward_jobs.

    Returns 404 if alias_id not found, 409 if status is not pending_review.
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT alias_id, matched_destination_id, status
            FROM studies
            WHERE alias_id = $1::uuid AND org_id = $2
            """,
            alias_id,
            org_id,
        )

    if row is None:
        return JSONResponse(
            status_code=404,
            content=_err("not_found", "Study not found"),
        )

    if row["status"] != StudyStatus.pending_review:
        return JSONResponse(
            status_code=409,
            content=_err(
                "not_pending_review",
                f"Study is not in pending_review status (current: {row['status']})",
            ),
        )

    dest_id = row["matched_destination_id"]
    if dest_id is None:
        return JSONResponse(
            status_code=409,
            content=_err("no_destination", "Study has no matched destination"),
        )

    # Transition pending_review → forwarding
    async with pool.acquire() as conn:
        updated = await conn.execute(
            """
            UPDATE studies
            SET status = $1, updated_at = now()
            WHERE alias_id = $2::uuid AND org_id = $3 AND status = $4
            """,
            StudyStatus.forwarding,
            alias_id,
            org_id,
            StudyStatus.pending_review,
        )

    if updated == "UPDATE 0":
        return JSONResponse(
            status_code=409,
            content=_err("not_pending_review", "Study is not in pending_review status"),
        )

    # Enqueue forward_job
    job = json.dumps({
        "org_id": org_id,
        "alias_id": alias_id,
        "destination_id": dest_id,
    })
    rdb.rpush(FORWARD_JOBS, job)
    logger.info(
        "Review approved: alias_id=%s org=%s → forwarding, destination=%d",
        alias_id, org_id, dest_id,
    )

    return {"status": "forwarding"}


# ── Reject ────────────────────────────────────────────────────────────────────


@router.post("/{alias_id}/reject", status_code=200)
async def reject_review(
    alias_id: str,
    user: dict = Depends(require_permission("studies:review")),
    pool: asyncpg.Pool = Depends(db.get_pool),
):
    """Reject a pending_review study: transition to blocked (terminal).

    Returns 404 if alias_id not found, 409 if status is not pending_review.
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT status
            FROM studies
            WHERE alias_id = $1::uuid AND org_id = $2
            """,
            alias_id,
            org_id,
        )

    if row is None:
        return JSONResponse(
            status_code=404,
            content=_err("not_found", "Study not found"),
        )

    if row["status"] != StudyStatus.pending_review:
        return JSONResponse(
            status_code=409,
            content=_err(
                "not_pending_review",
                f"Study is not in pending_review status (current: {row['status']})",
            ),
        )

    async with pool.acquire() as conn:
        updated = await conn.execute(
            """
            UPDATE studies
            SET status = $1, updated_at = now()
            WHERE alias_id = $2::uuid AND org_id = $3 AND status = $4
            """,
            StudyStatus.blocked,
            alias_id,
            org_id,
            StudyStatus.pending_review,
        )

    if updated == "UPDATE 0":
        return JSONResponse(
            status_code=409,
            content=_err("not_pending_review", "Study is not in pending_review status"),
        )

    logger.info("Review rejected: alias_id=%s org=%s → blocked", alias_id, org_id)

    return {"status": "blocked"}
