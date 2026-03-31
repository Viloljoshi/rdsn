"""Studies router — implements R18–R21.

Endpoints:
    GET  /studies                        — paginated list scoped to the caller's org
    GET  /studies/{alias_id}             — single study detail
    GET  /studies/{alias_id}/anonymised  — download anonymised DICOM
    POST /studies/{alias_id}/restore     — upload processed DICOM, enqueue restore job

All responses use alias_id only. study_instance_uid is never returned (PHI-correlatable).
All error responses use {"error": {"code": "...", "message": "..."}} structure.
"""

import io
import json
import logging

import asyncpg
import redis
from fastapi import APIRouter, BackgroundTasks, Depends, Query, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from minio import Minio
from minio.error import S3Error
from shared.study_status import StudyStatus

from .. import db, minio_client, redis_client
from ..dependencies import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/studies", dependencies=[Depends(get_current_user)])

# ── Helpers ───────────────────────────────────────────────────────────────────

_VALID_RESTORE_STATUSES = {StudyStatus.anonymised, StudyStatus.delivered}


def _err(code: str, message: str) -> dict[str, object]:
    return {"error": {"code": code, "message": message}}


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.get("")
async def list_studies(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
):
    """Return a paginated list of studies owned by the caller's org.

    Response schema projects alias_id only — study_instance_uid is never returned.
    """
    org_id = user["org_id"]
    offset = (page - 1) * limit

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT alias_id::text, status, created_at, updated_at
            FROM studies
            WHERE org_id = $1
            ORDER BY created_at DESC
            LIMIT $2 OFFSET $3
            """,
            org_id,
            limit,
            offset,
        )

    studies = [
        {
            "alias_id": r["alias_id"],
            "status": r["status"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
        }
        for r in rows
    ]
    return {"studies": studies, "page": page, "limit": limit}


@router.get("/{alias_id}")
async def get_study(
    alias_id: str,
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
):
    """Return detail for a single study.

    Returns 404 (not 403) when the alias_id belongs to a different org — prevents
    existence disclosure to callers with valid JWTs from other orgs.
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT alias_id::text, status, sha256_anonymised, sha256_restored,
                   created_at, updated_at
            FROM studies
            WHERE org_id = $1 AND alias_id = $2::uuid
            """,
            org_id,
            alias_id,
        )

    if row is None:
        return JSONResponse(
            status_code=404,
            content=_err("study_not_found", "Study not found"),
        )

    return {
        "alias_id": row["alias_id"],
        "status": row["status"],
        "sha256_anonymised": row["sha256_anonymised"],
        "sha256_restored": row["sha256_restored"],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }


async def _mark_delivered(pool: asyncpg.Pool, org_id: str, alias_id: str) -> None:
    """Background task: advance status to 'delivered' after a successful download.

    Uses a conditional UPDATE (WHERE status = 'anonymised') so repeated downloads
    after the first are no-ops — idempotent.
    """
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE studies
                SET status = $1, updated_at = now()
                WHERE org_id = $2 AND alias_id = $3::uuid AND status = $4
                """,
                StudyStatus.delivered,
                org_id,
                alias_id,
                StudyStatus.anonymised,
            )
    except Exception:
        logger.exception(
            "Failed to mark study delivered: org=%s alias_id=%s", org_id, alias_id
        )


@router.get("/{alias_id}/anonymised")
async def download_anonymised(
    alias_id: str,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
    minio: Minio = Depends(minio_client.get_client),
):
    """Stream the anonymised DICOM file.

    The status transition to 'delivered' fires as a BackgroundTask after the
    full response has been sent — not before streaming begins. The endpoint
    serves the file regardless of current status (re-downloads after 'delivered'
    are allowed; the conditional UPDATE makes the status change idempotent).
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT alias_id FROM studies WHERE org_id = $1 AND alias_id = $2::uuid",
            org_id,
            alias_id,
        )

    if row is None:
        return JSONResponse(
            status_code=404,
            content=_err("study_not_found", "Study not found"),
        )

    s3_key = f"{org_id}/{alias_id}.dcm"
    try:
        response = minio.get_object("anonymised", s3_key)
        try:
            data = response.read()
        finally:
            response.close()
            response.release_conn()
    except S3Error as exc:
        if exc.code == "NoSuchKey":
            return JSONResponse(
                status_code=404,
                content=_err("file_not_found", "Anonymised file not found in storage"),
            )
        logger.exception("MinIO error fetching %s/%s", "anonymised", s3_key)
        return JSONResponse(
            status_code=502,
            content=_err("storage_error", "Storage error retrieving file"),
        )

    background_tasks.add_task(_mark_delivered, pool, org_id, alias_id)

    return StreamingResponse(
        io.BytesIO(data),
        media_type="application/dicom",
        headers={
            "Content-Disposition": f'attachment; filename="{alias_id}.dcm"',
            "Content-Length": str(len(data)),
        },
    )


@router.post("/{alias_id}/restore")
async def upload_restore(
    alias_id: str,
    file: UploadFile,
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
    minio: Minio = Depends(minio_client.get_client),
    rdb: redis.Redis = Depends(redis_client.get_client),
):
    """Accept a processed DICOM upload and enqueue a restore job.

    Validates:
    - Ownership (org_id from JWT must match the study's org_id)
    - Status must be 'anonymised' or 'delivered' — returns 409 otherwise

    Returns 202 Accepted. The Restore Engine processes the job asynchronously.
    """
    org_id = user["org_id"]
    actor = user["sub"]

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT alias_id, status FROM studies WHERE org_id = $1 AND alias_id = $2::uuid",
            org_id,
            alias_id,
        )

    if row is None:
        return JSONResponse(
            status_code=404,
            content=_err("study_not_found", "Study not found"),
        )

    if row["status"] not in _VALID_RESTORE_STATUSES:
        return JSONResponse(
            status_code=409,
            content=_err(
                "invalid_status",
                "Study is not in a state that allows restore. "
                "Only studies with status 'anonymised' or 'delivered' can be restored.",
            ),
        )

    # Read upload into memory (files in demo scope are single DICOM instances, not full series)
    raw_bytes = await file.read()
    filename = file.filename or f"{alias_id}_processed.dcm"
    s3_key = f"processed/{org_id}/{alias_id}/{filename}"

    minio.put_object(
        "processed",
        s3_key,
        io.BytesIO(raw_bytes),
        length=len(raw_bytes),
        content_type="application/dicom",
    )
    logger.info("Uploaded processed file: %s/%s", "processed", s3_key)

    # Advance status to 'restoring' — conditional on current status being valid
    async with pool.acquire() as conn:
        rowcount_str = await conn.execute(
            """
            UPDATE studies
            SET status = $1, updated_at = now()
            WHERE org_id = $2 AND alias_id = $3::uuid AND status = ANY($4::text[])
            """,
            StudyStatus.restoring,
            org_id,
            alias_id,
            list(_VALID_RESTORE_STATUSES),
        )

    # asyncpg returns "UPDATE N" — extract the count
    updated = int(rowcount_str.split()[-1])
    if updated == 0:
        # Race: status changed between the SELECT and this UPDATE — treat as 409
        return JSONResponse(
            status_code=409,
            content=_err("status_changed", "Study status changed — please retry"),
        )

    job = json.dumps(
        {"org_id": org_id, "alias_id": alias_id, "s3_key": s3_key, "actor": actor}
    )
    rdb.lpush("restore_jobs", job)
    logger.info("Enqueued restore_job: org=%s alias_id=%s", org_id, alias_id)

    return JSONResponse(
        status_code=202,
        content={"alias_id": alias_id, "status": StudyStatus.restoring},
    )
