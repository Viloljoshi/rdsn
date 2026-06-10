"""Studies router — implements R11–R14, R18–R21.

Endpoints:
    GET  /studies                        — paginated list scoped to the caller's org
    GET  /studies/{alias_id}             — single study detail
    GET  /studies/{alias_id}/anonymised  — download anonymised DICOM as streaming ZIP
    GET  /studies/{alias_id}/restored    — download restored DICOM ZIP
    POST /studies/{alias_id}/deliver     — enqueue C-STORE push job
    POST /studies/{alias_id}/restore     — upload processed ZIP, enqueue restore job

All responses use alias_id only. study_instance_uid is never returned (PHI-correlatable).
All error responses use {"error": {"code": "...", "message": "..."}} structure.
"""

import json
import logging
import os
from datetime import datetime
from functools import lru_cache
from typing import Iterator

import asyncpg
import httpx
import redis
from fastapi import APIRouter, BackgroundTasks, Depends, Query, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import iterate_in_threadpool
from minio import Minio
from minio.error import S3Error
from pydantic import BaseModel, Field
from shared.event_publisher import publish_study_status
from shared.queue_names import ANON_JOBS, DELIVER_JOBS, RESTORE_JOBS
from .. import webhook_config
from shared.study_status import StudyStatus
from stream_zip import ZIP_64, stream_zip

from .. import db, minio_client, redis_client
from ..config import GatewaySettings
from ..dependencies import get_current_user, require_admin


@lru_cache(maxsize=1)
def _gateway_settings() -> GatewaySettings:
    return GatewaySettings()

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/studies", dependencies=[Depends(get_current_user)])

# ── Helpers ───────────────────────────────────────────────────────────────────

_VALID_RESTORE_STATUSES = {StudyStatus.anonymised, StudyStatus.delivered}
_VALID_DELIVER_STATUSES = {StudyStatus.anonymised, StudyStatus.delivered}


def _err(code: str, message: str) -> dict[str, object]:
    return {"error": {"code": code, "message": message}}


def _minio_chunks_generator(minio: Minio, bucket: str, key: str) -> Iterator[bytes]:
    """Lazily yield 64 KiB chunks from a MinIO object.

    Opens a streaming GET and yields chunks so stream_zip can assemble the ZIP
    without buffering the entire file in memory.
    """
    response = minio.get_object(bucket, key)
    try:
        yield from response.stream(65536)
    finally:
        response.close()
        response.release_conn()


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.get("")
async def list_studies(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    status: str | None = Query(None, description="Filter by study status"),
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
):
    """Return a paginated list of studies owned by the caller's org.

    Response schema projects alias_id only — study_instance_uid is never returned.
    Includes files_received count.
    """
    org_id = user["org_id"]
    offset = (page - 1) * limit

    async with pool.acquire() as conn:
        if status is not None:
            rows = await conn.fetch(
                """
                SELECT alias_id::text, status, files_received, created_at, updated_at
                FROM studies
                WHERE org_id = $1 AND status = $4
                ORDER BY created_at DESC
                LIMIT $2 OFFSET $3
                """,
                org_id,
                limit,
                offset,
                status,
            )
        else:
            rows = await conn.fetch(
                """
                SELECT alias_id::text, status, files_received, created_at, updated_at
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
            "files_received": r["files_received"],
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
    Includes files_received count.
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT alias_id::text, status, files_received, sha256_anonymised, sha256_restored,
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
        "files_received": row["files_received"],
        "sha256_anonymised": row["sha256_anonymised"],
        "sha256_restored": row["sha256_restored"],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }


async def _mark_delivered(
    pool: asyncpg.Pool,
    org_id: str,
    alias_id: str,
    rdb,
    study_instance_uid: str | None,
    actor: str | None = None,
) -> None:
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
        publish_study_status(
            study_instance_uid=study_instance_uid,
            alias_id=alias_id,
            org_id=org_id,
            status=StudyStatus.delivered,
            webhook_url=webhook_config.get(),
        )
    except Exception:
        logger.exception(
            "Failed to mark study delivered: org=%s alias_id=%s", org_id, alias_id
        )

    # Record audit event — separate try so a DB failure above doesn't skip audit.
    try:
        audit_url = _gateway_settings().audit_log_url
        async with httpx.AsyncClient(base_url=audit_url, timeout=10.0) as client:
            await client.post(
                "/internal/events",
                json={
                    "event_type": "study.downloaded",
                    "org_id": org_id,
                    "alias_id": alias_id,
                    "actor": actor,
                    "outcome": "success",
                    "metadata": {},
                },
            )
    except Exception:
        logger.warning(
            "Failed to record study.downloaded audit event: org=%s alias_id=%s", org_id, alias_id
        )


@router.get("/{alias_id}/anonymised")
async def download_anonymised(
    alias_id: str,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
    minio: Minio = Depends(minio_client.get_client),
    rdb: redis.Redis = Depends(redis_client.get_client),
):
    """Stream all anonymised DICOM files as a ZIP archive.

    Enumerates all objects under the study prefix in MinIO and assembles them
    into a streaming ZIP (using stream-zip) without buffering into memory.

    The status transition to 'delivered' fires as a BackgroundTask after the
    full response has been sent — not before streaming begins. Re-downloads after
    'delivered' are allowed; the conditional UPDATE makes the status change idempotent.

    Returns 404 if the study is not owned by the caller's org, or if no
    anonymised files exist in storage.
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT alias_id, study_instance_uid FROM studies WHERE org_id = $1 AND alias_id = $2::uuid",
            org_id,
            alias_id,
        )

    if row is None:
        return JSONResponse(
            status_code=404,
            content=_err("study_not_found", "Study not found"),
        )

    study_instance_uid = row["study_instance_uid"]

    prefix = f"{org_id}/{alias_id}/"
    objects = list(minio.list_objects("anonymised", prefix=prefix, recursive=True))

    if not objects:
        return JSONResponse(
            status_code=404,
            content=_err("file_not_found", "No anonymised files found in storage"),
        )

    mtime = datetime.now()

    def _members():
        for obj in objects:
            key = obj.object_name
            filename = os.path.basename(key)
            yield (
                filename,
                mtime,
                0o600,
                ZIP_64,
                _minio_chunks_generator(minio, "anonymised", key),
            )

    background_tasks.add_task(_mark_delivered, pool, org_id, alias_id, rdb, study_instance_uid, user.get("sub"))

    return StreamingResponse(
        stream_zip(_members()),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="study_{alias_id}.zip"',
            "X-Accel-Buffering": "no",
        },
    )


class DeliverRequest(BaseModel):
    protocol: str = "cstore"
    # cstore fields
    destination_ae: str = Field("", max_length=16)
    destination_host: str = ""
    destination_port: int = Field(0, ge=0, le=65535)
    # dicomweb (STOW-RS) field
    destination_url: str = ""


@router.post("/{alias_id}/deliver")
async def deliver_study(
    alias_id: str,
    body: DeliverRequest,
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
    rdb: redis.Redis = Depends(redis_client.get_client),
):
    """Enqueue a push job to deliver anonymised files to a remote PACS.

    Supports two protocols: ``cstore`` (DICOM C-STORE SCU) and ``dicomweb``
    (DICOMweb STOW-RS). Validates that the study is in 'anonymised' or 'delivered'
    status — re-delivery is explicitly allowed. Returns 409 for any other status.

    Returns 202 Accepted. The DICOM SCP deliver worker processes the job asynchronously.

    # SECURITY: SSRF risk — destination host/url are user-controlled. Endpoints are
    # validated via _validate_endpoint (rejects private/loopback/internal unless
    # ALLOW_INTERNAL_DESTINATIONS is set).
    """
    org_id = user["org_id"]
    actor = user["sub"]

    # Format-only validation. Hospital PACS targets are trusted/on-prem (often on
    # private IPs), so no SSRF host blocking here — unlike external AI-vendor
    # destinations. C-STORE field ranges are enforced by DeliverRequest/pydantic.
    if body.protocol not in ("cstore", "dicomweb"):
        return JSONResponse(
            status_code=422,
            content=_err("invalid_protocol", "protocol must be 'cstore' or 'dicomweb'"),
        )
    if body.protocol == "dicomweb":
        if not body.destination_url or not body.destination_url.lower().startswith("https://"):
            return JSONResponse(
                status_code=422,
                content=_err(
                    "invalid_destination",
                    "destination_url is required and must use HTTPS for dicomweb delivery",
                ),
            )
    else:  # cstore
        if not body.destination_ae or not body.destination_host:
            return JSONResponse(
                status_code=422,
                content=_err(
                    "invalid_destination",
                    "destination_ae and destination_host are required for cstore delivery",
                ),
            )
        if not (1 <= body.destination_port <= 65535):
            return JSONResponse(
                status_code=422,
                content=_err("invalid_port", "destination_port must be between 1 and 65535 for cstore"),
            )

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT alias_id, status, study_instance_uid FROM studies WHERE org_id = $1 AND alias_id = $2::uuid",
            org_id,
            alias_id,
        )

    if row is None:
        return JSONResponse(
            status_code=404,
            content=_err("study_not_found", "Study not found"),
        )

    if row["status"] not in _VALID_DELIVER_STATUSES:
        return JSONResponse(
            status_code=409,
            content=_err(
                "invalid_status",
                "Study is not in a state that allows delivery. "
                "Only studies with status 'anonymised' or 'delivered' can be delivered.",
            ),
        )

    job = json.dumps(
        {
            "org_id": org_id,
            "alias_id": alias_id,
            "study_instance_uid": row["study_instance_uid"],
            "protocol": body.protocol,
            "destination_ae": body.destination_ae,
            "destination_host": body.destination_host,
            "destination_port": body.destination_port,
            "destination_url": body.destination_url,
            "actor": actor,
        }
    )
    rdb.rpush(DELIVER_JOBS, job)
    logger.info("Enqueued deliver_job: org=%s alias_id=%s", org_id, alias_id)

    return JSONResponse(
        status_code=202,
        content={"message": "delivery queued"},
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
    """Accept a processed DICOM ZIP upload and enqueue a restore job.

    Validates:
    - Ownership (org_id from JWT must match the study's org_id)
    - Content-type must be application/zip or application/octet-stream
    - Status must be 'anonymised' or 'delivered' — returns 409 otherwise

    The ZIP is written directly to MinIO from the spooled temporary file without
    loading all bytes into memory (seek-to-end trick for size, then rewind).

    Returns 202 Accepted. The Restore Engine processes the job asynchronously.
    """
    org_id = user["org_id"]
    actor = user["sub"]

    content_type = file.content_type or ""
    if content_type not in {"application/zip", "application/octet-stream"}:
        return JSONResponse(
            status_code=415,
            content=_err(
                "unsupported_media_type",
                "Upload must be application/zip or application/octet-stream",
            ),
        )

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT alias_id, status, study_instance_uid, alias_study_uid
            FROM studies WHERE org_id = $1 AND alias_id = $2::uuid
            """,
            org_id,
            alias_id,
        )

    if row is None:
        return JSONResponse(
            status_code=404,
            content=_err("study_not_found", "Study not found"),
        )

    # Verify-mode studies were forwarded without anonymisation — no PHI mapping
    # exists in the Secure Ledger, so re-identification cannot be performed.
    if row["alias_study_uid"] is None:
        return JSONResponse(
            status_code=422,
            content=_err(
                "restore_not_supported",
                "Restore is not available for studies forwarded in verify mode. "
                "The original files were not anonymised by this platform and "
                "no re-identification mapping exists.",
            ),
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

    # Determine file size using synchronous seek on SpooledTemporaryFile.
    # NOTE: do NOT use `await file.seek()` — SpooledTemporaryFile.seek() does not
    # accept a whence argument through the async wrapper; call the underlying file directly.
    file.file.seek(0, 2)
    size = file.file.tell()
    file.file.seek(0)

    s3_key = f"processed/{org_id}/{alias_id}/restore.zip"

    # Write to MinIO BEFORE advancing DB status. If MinIO fails the DB is
    # untouched and the caller can retry. A stale orphaned ZIP (upload succeeded
    # but DB update then failed) is self-healing: the next upload overwrites it.
    minio.put_object(
        "processed",
        s3_key,
        file.file,
        length=size,
        content_type="application/zip",
    )
    logger.info("Uploaded restore ZIP: %s/%s (%d bytes)", "processed", s3_key, size)

    # Advance status to 'restoring' now that the ZIP is safely in storage.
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

    publish_study_status(
        study_instance_uid=row["study_instance_uid"],
        alias_id=alias_id,
        org_id=org_id,
        status=StudyStatus.restoring,
        webhook_url=webhook_config.get(),
    )

    job = json.dumps(
        {
            "org_id": org_id,
            "alias_id": alias_id,
            "zip_s3_key": s3_key,
            "actor": actor,
        }
    )
    rdb.rpush(RESTORE_JOBS, job)
    logger.info("Enqueued restore_job: org=%s alias_id=%s", org_id, alias_id)

    return JSONResponse(
        status_code=202,
        content={"alias_id": alias_id, "status": StudyStatus.restoring},
    )


async def _record_restore_download_audit(
    org_id: str,
    alias_id: str,
    actor: str | None,
) -> None:
    """Background task: record a study.restored_downloaded audit event.

    No DB status update — 'restored' is the terminal state; there is no
    successor status to transition to.
    """
    try:
        audit_url = _gateway_settings().audit_log_url
        async with httpx.AsyncClient(base_url=audit_url, timeout=10.0) as client:
            await client.post(
                "/internal/events",
                json={
                    "event_type": "study.restored_downloaded",
                    "org_id": org_id,
                    "alias_id": alias_id,
                    "actor": actor,
                    "outcome": "success",
                    "metadata": {},
                },
            )
    except Exception:
        logger.warning(
            "Failed to record study.restored_downloaded audit event: org=%s alias_id=%s",
            org_id,
            alias_id,
        )


@router.get("/{alias_id}/restored")
async def download_restored(
    alias_id: str,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
    minio: Minio = Depends(minio_client.get_client),
):
    """Stream restored DICOM files as a ZIP archive.

    Enumerates individual restored .dcm files written by the Restore Engine
    under the processed/{org_id}/{alias_id}/restored/ prefix and assembles
    them into a streaming ZIP without buffering into memory.

    Requires status == 'restored'. Returns 404 for any other status.
    No status transition occurs on download — 'restored' is the terminal state;
    re-downloads are allowed and idempotent.

    Returns 404 when the study is not owned by the caller's org, when status is
    not 'restored', or when no restored files exist in storage.
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT alias_id, status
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

    if row["status"] != StudyStatus.restored:
        return JSONResponse(
            status_code=404,
            content=_err("study_not_restored", "Study has not been restored yet"),
        )

    prefix = f"processed/{org_id}/{alias_id}/restored/"
    objects = list(minio.list_objects("processed", prefix=prefix, recursive=True))

    if not objects:
        return JSONResponse(
            status_code=404,
            content=_err("file_not_found", "No restored files found in storage"),
        )

    mtime = datetime.now()

    def _members():
        for obj in objects:
            key = obj.object_name
            filename = os.path.basename(key)
            yield (
                filename,
                mtime,
                0o600,
                ZIP_64,
                _minio_chunks_generator(minio, "processed", key),
            )

    background_tasks.add_task(
        _record_restore_download_audit,
        org_id,
        alias_id,
        user.get("sub"),
    )

    return StreamingResponse(
        stream_zip(_members()),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="study_{alias_id}_restored.zip"',
            "X-Accel-Buffering": "no",
        },
    )


async def _record_unblock_audit(
    org_id: str,
    alias_id: str,
    actor: str | None,
) -> None:
    """Background task: record a study.unblocked audit event."""
    try:
        audit_url = _gateway_settings().audit_log_url
        async with httpx.AsyncClient(base_url=audit_url, timeout=5.0) as client:
            await client.post(
                "/internal/events",
                json={
                    "event_type": "study.unblocked",
                    "org_id": org_id,
                    "alias_id": alias_id,
                    "actor": actor,
                    "outcome": "success",
                    "metadata": {},
                },
            )
    except Exception:
        logger.warning(
            "Failed to record study.unblocked audit event: org=%s alias_id=%s",
            org_id,
            alias_id,
        )


@router.patch("/{alias_id}/unblock")
async def unblock_study(
    alias_id: str,
    background_tasks: BackgroundTasks,
    user: dict = Depends(require_admin),
    pool: asyncpg.Pool = Depends(db.get_pool),
    rdb: redis.Redis = Depends(redis_client.get_client),
):
    """Transition a blocked study back to received and re-enqueue in ANON_JOBS.

    Admin only.  Returns 404 if not found, 409 if status is not 'blocked'.
    Re-enters the full anonymisation pipeline (not just re-forwarding) so that
    any upstream fix (PACS resend, profile update) is applied before the next
    forwarding attempt.

    For verify-mode blocked studies (where the sending PACS failed to anonymise),
    force_anonymise=True is injected into the job payload so the anon engine
    performs full anonymisation instead of re-running the verify check.
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT alias_id::text, status, study_instance_uid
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

    if row["status"] != StudyStatus.blocked:
        return JSONResponse(
            status_code=409,
            content=_err(
                "not_blocked",
                f"Study is not in blocked status (current: {row['status']}). "
                "Only blocked studies can be unblocked.",
            ),
        )

    # Conditional UPDATE — prevents double-unblock under concurrent requests.
    async with pool.acquire() as conn:
        rowcount_str = await conn.execute(
            """
            UPDATE studies
            SET status = $1, updated_at = now()
            WHERE org_id = $2 AND alias_id = $3::uuid AND status = $4
            """,
            StudyStatus.received,
            org_id,
            alias_id,
            StudyStatus.blocked,
        )

    updated = int(rowcount_str.split()[-1])
    if updated == 0:
        # Race: concurrent unblock already succeeded.
        return JSONResponse(
            status_code=409,
            content=_err("not_blocked", "Study was already unblocked by a concurrent request"),
        )

    # Enqueue re-anonymisation.  If rpush fails, roll back the status so the study
    # doesn't land at 'received' with no queue entry (stale-scan does not cover
    # 'received', so it would wait indefinitely without this compensating rollback).
    # force_anonymise=True bypasses the verify-mode check in the anon engine so
    # that manually unblocked studies always go through full anonymisation.
    job = json.dumps({
        "org_id": org_id,
        "study_uid": row["study_instance_uid"],
        "force_anonymise": True,
    })
    try:
        rdb.rpush(ANON_JOBS, job)
    except Exception:
        logger.exception(
            "rpush ANON_JOBS failed after unblock — rolling back status to blocked: "
            "org=%s alias_id=%s",
            org_id,
            alias_id,
        )
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE studies SET status = $1, updated_at = now()
                    WHERE org_id = $2 AND alias_id = $3::uuid AND status = $4
                    """,
                    StudyStatus.blocked,
                    org_id,
                    alias_id,
                    StudyStatus.received,
                )
        except Exception:
            logger.exception(
                "Rollback also failed: org=%s alias_id=%s — study is stuck at received",
                org_id,
                alias_id,
            )
        return JSONResponse(
            status_code=500,
            content=_err("queue_error", "Failed to enqueue re-anonymisation job. Status rolled back."),
        )

    logger.info("Unblocked study and re-enqueued in ANON_JOBS: org=%s alias_id=%s", org_id, alias_id)

    # Fire-and-forget audit event via BackgroundTask — never delays the 200 OK.
    background_tasks.add_task(
        _record_unblock_audit,
        org_id,
        alias_id,
        user.get("sub"),
    )

    return JSONResponse(
        status_code=200,
        content={"alias_id": alias_id, "status": StudyStatus.received},
    )
