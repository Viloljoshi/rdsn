"""AI result webhook endpoint.

Receives AI analysis results from vendor callbacks, authenticates them via
HMAC-SHA256 or Bearer token, stores the result in MinIO, and enqueues a
reidentify_jobs entry for the Result Engine.

Route: POST /results/{alias_id}

Auth (verified before meaningful enumeration):
  - HMAC-SHA256: X-Signature-SHA256: sha256=<hexdigest> over the raw body
  - Bearer token: Authorization: Bearer <webhook_secret>
Both compare using hmac.compare_digest for timing-safety.

No JWT authentication — this endpoint is called by AI vendors, not the
dashboard. Do NOT add Depends(get_current_user) to this router.
"""

import base64
import hashlib
import hmac as hmac_lib
import io
import json
import logging

import asyncpg
import redis
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from minio import Minio

from shared.crypto import decrypt_phi
from shared.queue_names import REIDENTIFY_JOBS
from shared.study_status import StudyStatus

from .. import db, minio_client, redis_client
from ..config import GatewaySettings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/results", tags=["results"])

# Max payload size in bytes (500 MiB).
_MAX_RESULT_BYTES = 500 * 1024 * 1024

# DICOM Part-10 magic: 128-byte preamble followed by "DICM".
_DICOM_MAGIC_OFFSET = 128
_DICOM_MAGIC = b"DICM"


def _err(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


def _gateway_settings() -> GatewaySettings:
    return GatewaySettings()


def _encryption_key() -> bytes:
    return base64.b64decode(_gateway_settings().credentials_encryption_key)


def _is_dicom(raw: bytes) -> bool:
    """Return True if raw bytes look like a DICOM Part 10 file."""
    return (
        len(raw) > _DICOM_MAGIC_OFFSET + 4
        and raw[_DICOM_MAGIC_OFFSET : _DICOM_MAGIC_OFFSET + 4] == _DICOM_MAGIC
    )


def _verify_hmac(body: bytes, secret: str, sig_header: str | None) -> bool:
    """Return True if X-Signature-SHA256 header matches HMAC-SHA256(secret, body)."""
    if not sig_header or not sig_header.startswith("sha256="):
        return False
    expected = hmac_lib.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac_lib.compare_digest(expected, sig_header[len("sha256="):])


def _verify_bearer(secret: str, auth_header: str | None) -> bool:
    """Return True if Authorization: Bearer header matches the webhook_secret."""
    if not auth_header or not auth_header.startswith("Bearer "):
        return False
    return hmac_lib.compare_digest(secret, auth_header[len("Bearer "):])


@router.post("/{alias_id}", status_code=200)
async def receive_result(
    alias_id: str,
    request: Request,
    x_signature_sha256: str | None = Header(None, alias="X-Signature-SHA256"),
    authorization: str | None = Header(None, alias="Authorization"),
    pool: asyncpg.Pool = Depends(db.get_pool),
    minio: Minio = Depends(minio_client.get_client),
    rdb: redis.Redis = Depends(redis_client.get_client),
):
    """Receive an AI analysis result from a vendor webhook callback.

    Authenticates using per-destination HMAC-SHA256 or Bearer token before
    any meaningful DB enumeration. On success: stores result in MinIO,
    transitions study status to results_received, enqueues reidentify_jobs.
    """
    # ── Read body with size enforcement ──────────────────────────────────────
    body = await request.body()
    if len(body) > _MAX_RESULT_BYTES:
        return JSONResponse(
            status_code=413,
            content=_err(
                "payload_too_large",
                f"Result payload exceeds maximum allowed size of {_MAX_RESULT_BYTES} bytes",
            ),
        )

    # ── Load study to get org_id and matched_destination_id ──────────────────
    # Return 401 (not 404) for unknown alias_id to prevent enumeration.
    async with pool.acquire() as conn:
        study_row = await conn.fetchrow(
            """
            SELECT org_id, status, matched_destination_id, edge_id
            FROM studies
            WHERE alias_id = $1::uuid
            """,
            alias_id,
        )

    if study_row is None:
        return JSONResponse(
            status_code=401,
            content=_err("unauthorized", "Authentication failed"),
        )

    org_id = study_row["org_id"]
    dest_id = study_row["matched_destination_id"]

    if dest_id is None:
        return JSONResponse(
            status_code=401,
            content=_err("unauthorized", "Authentication failed"),
        )

    # ── Load and decrypt the destination's webhook_secret ────────────────────
    key = _encryption_key()
    async with pool.acquire() as conn:
        dest_row = await conn.fetchrow(
            """
            SELECT webhook_secret_encrypted, webhook_secret_nonce
            FROM ai_destinations
            WHERE id = $1 AND org_id = $2 AND enabled = TRUE
            """,
            dest_id,
            org_id,
        )

    if dest_row is None or dest_row["webhook_secret_encrypted"] is None:
        return JSONResponse(
            status_code=401,
            content=_err("unauthorized", "Authentication failed"),
        )

    try:
        webhook_secret = decrypt_phi(
            bytes(dest_row["webhook_secret_encrypted"]),
            bytes(dest_row["webhook_secret_nonce"]),
            key,
        ).decode()
    except Exception:
        logger.exception("Failed to decrypt webhook_secret for alias_id=%s", alias_id)
        return JSONResponse(
            status_code=401,
            content=_err("unauthorized", "Authentication failed"),
        )

    # ── Verify HMAC or Bearer ─────────────────────────────────────────────────
    if not (_verify_hmac(body, webhook_secret, x_signature_sha256) or
            _verify_bearer(webhook_secret, authorization)):
        logger.warning("Webhook auth failed for alias_id=%s", alias_id)
        return JSONResponse(
            status_code=401,
            content=_err("unauthorized", "Authentication failed"),
        )

    # ── Validate study is in 'forwarded' status ───────────────────────────────
    if study_row["status"] != StudyStatus.forwarded:
        return JSONResponse(
            status_code=409,
            content=_err(
                "study_not_forwarded",
                f"Study is not in 'forwarded' status (current: {study_row['status']})",
            ),
        )

    # ── Detect format and store in MinIO results/ bucket ─────────────────────
    is_dicom = _is_dicom(body)
    ext = "dcm" if is_dicom else "bin"
    result_key = f"results/{org_id}/{alias_id}/result.{ext}"

    minio.put_object(
        "results",
        result_key,
        io.BytesIO(body),
        length=len(body),
        content_type="application/dicom" if is_dicom else "application/octet-stream",
    )
    logger.info(
        "Result stored: alias_id=%s key=%s is_dicom=%s bytes=%d",
        alias_id, result_key, is_dicom, len(body),
    )

    # ── Edge-origin: central holds no PHI vault entry, so it must NOT re-identify.
    #    Hold the de-identified result at ai_result_available for the edge to poll;
    #    do NOT enqueue REIDENTIFY_JOBS (which would 404 on the absent ledger). ──
    if study_row["edge_id"] is not None:
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE studies
                SET status = $1, updated_at = now()
                WHERE alias_id = $2::uuid AND status = $3
                """,
                StudyStatus.ai_result_available,
                alias_id,
                StudyStatus.forwarded,
            )
        logger.info("edge result held for poll: alias_id=%s (no central re-id)", alias_id)
        return {"status": "accepted"}

    # ── Central-origin: advance to results_received and enqueue re-identification ─
    async with pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE studies
            SET status = $1, updated_at = now()
            WHERE alias_id = $2::uuid AND status = $3
            """,
            StudyStatus.results_received,
            alias_id,
            StudyStatus.forwarded,
        )

    # ── Enqueue reidentify_jobs ───────────────────────────────────────────────
    job = json.dumps({
        "org_id": org_id,
        "alias_id": alias_id,
        "result_key": result_key,
        "is_dicom": is_dicom,
    })
    rdb.rpush(REIDENTIFY_JOBS, job)
    logger.info("Enqueued reidentify_job for alias_id=%s", alias_id)

    return {"status": "accepted"}
