"""Edge-ingest endpoints — the platform's only inputs from edge proxies.

In the edge-anonymisation architecture the platform never receives raw DICOM and
never sees PHI. Edge agents anonymise locally, keep the PHI vault locally, and
push **only**:

  * ``POST /edge/studies/status``                        — study status + non-PHI metadata
  * ``POST /edge/studies/{alias_id}/anonymised``         — anonymised ZIP (single upload, < 256 MB)
  * ``POST /edge/studies/{alias_id}/upload/initiate``    — begin a multipart upload
  * ``POST /edge/studies/{alias_id}/upload/part``        — upload one 256 MB part
  * ``POST /edge/studies/{alias_id}/upload/complete``    — assemble parts → MinIO object

The multipart endpoints handle studies too large for a single HTTP request (> 256 MB).
MinIO assembles the parts server-side; the final object lands in the same
``anonymised/{org}/{alias_id}/`` layout the dashboard already reads from.

Both paths are JWT-protected (the per-site edge token carries ``org_id``).
"""

from __future__ import annotations

import io
import json
import tempfile
import zipfile
from datetime import timedelta

import asyncpg
import redis as _redis
from fastapi import APIRouter, Depends, Request, UploadFile, status
from fastapi.responses import JSONResponse
from minio import Minio
from minio.datatypes import Part
from pydantic import BaseModel, Field
from shared.event_publisher import publish_study_status

from .. import db, minio_client, redis_client
from ..dependencies import get_current_user

router = APIRouter(prefix="/edge", dependencies=[Depends(get_current_user)])

_ANONYMISED_BUCKET = "anonymised"

# Multipart uploads are tracked in Valkey under rs:mpu:{org_id}:{alias_id}.
# A 24-hour TTL covers any realistic upload duration and self-cleans abandoned
# uploads (MinIO will also expire the incomplete parts via its lifecycle policy).
_MPU_TTL = int(timedelta(hours=24).total_seconds())
_MPU_KEY_PREFIX = "rs:mpu"


def _mpu_key(org_id: str, alias_id: str) -> str:
    return f"{_MPU_KEY_PREFIX}:{org_id}:{alias_id}"

# Statuses an edge proxy may report (Phase 1 + AI-routing branch of the pipeline).
# Must stay in sync with the dashboard's AI_ROUTING_STATUSES (PipelineProgress.tsx);
# any status the edge emits but the gateway omits here is rejected with 422 and the
# dashboard's pipeline silently stalls at the last accepted step.
_ALLOWED_STATUSES = frozenset(
    {"received", "anonymising", "anonymised", "blocked", "pending_review",
     "forwarding", "forwarded", "forwarding_failed", "results_received",
     "reidentifying", "ai_completed", "ai_result_delivered", "ai_result_failed"}
)


def _err(code: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=code, content={"error": {"code": "edge_ingest", "message": message}})


class StatusEvent(BaseModel):
    alias_id: str
    alias_study_uid: str = Field(..., description="Anonymised study UID — the row key (not PHI)")
    status: str
    files_received: int = 0
    sha256_anonymised: str | None = None
    modality: str | None = None
    # Non-PHI provenance/audit for the dashboard.
    source_ae: str | None = None
    # Name of the edge CLI instance that reported this study (set in the config page).
    cli_name: str | None = None
    # How the study was ingested at the edge: "pacs" or "local". Lets the dashboard
    # tailor the pipeline (local mode has no "Returned to PACS" stage).
    input_source: str | None = None
    profile: str | None = None
    compliance_codes: list[str] | None = None
    # Burnt-in pixel-redaction audit (non-PHI: a count + whether the pass ran).
    pixel_pass_ran: bool | None = None
    pixel_regions_redacted: int | None = None


@router.post("/studies/status")
async def report_status(
    body: StatusEvent,
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
):
    """Upsert a study's status + non-PHI metadata from an edge proxy.

    Keyed by (org_id, alias_study_uid). Never accepts or stores PHI.
    """
    org_id = user["org_id"]
    if body.status not in _ALLOWED_STATUSES:
        return _err(422, f"status {body.status!r} not allowed")

    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO studies (
                org_id, study_instance_uid, alias_id, alias_study_uid, status,
                files_received, sha256_anonymised, modality, source_ae_title, cli_name,
                input_source, anon_profile, compliance_codes, pixel_pass_ran, pixel_regions_redacted,
                created_at, updated_at
            )
            VALUES ($1, $2, $3::uuid, $2, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, now(), now())
            ON CONFLICT (org_id, study_instance_uid) DO UPDATE SET
                status            = EXCLUDED.status,
                -- Preserve the highest reported count: later status events (e.g.
                -- ai_completed) omit files_received, so it defaults to 0 and a
                -- straight overwrite would clobber the real count back to 0.
                files_received    = GREATEST(EXCLUDED.files_received, studies.files_received),
                alias_id          = EXCLUDED.alias_id,
                sha256_anonymised = COALESCE(EXCLUDED.sha256_anonymised, studies.sha256_anonymised),
                modality          = COALESCE(EXCLUDED.modality, studies.modality),
                source_ae_title   = COALESCE(EXCLUDED.source_ae_title, studies.source_ae_title),
                cli_name          = COALESCE(EXCLUDED.cli_name, studies.cli_name),
                input_source      = COALESCE(EXCLUDED.input_source, studies.input_source),
                anon_profile      = COALESCE(EXCLUDED.anon_profile, studies.anon_profile),
                compliance_codes  = COALESCE(EXCLUDED.compliance_codes, studies.compliance_codes),
                pixel_pass_ran    = COALESCE(EXCLUDED.pixel_pass_ran, studies.pixel_pass_ran),
                pixel_regions_redacted = COALESCE(EXCLUDED.pixel_regions_redacted, studies.pixel_regions_redacted),
                updated_at        = now()
            """,
            org_id, body.alias_study_uid, body.alias_id, body.status,
            body.files_received, body.sha256_anonymised, body.modality, body.source_ae, body.cli_name,
            body.input_source, body.profile, body.compliance_codes, body.pixel_pass_ran, body.pixel_regions_redacted,
        )

    # alias_study_uid is an anonymised UID — safe to pass to the webhook.
    publish_study_status(
        study_instance_uid=body.alias_study_uid,
        alias_id=body.alias_id,
        org_id=org_id,
        status=body.status,
    )
    return {"alias_id": body.alias_id, "status": body.status}


@router.post("/studies/{alias_id}/anonymised")
async def upload_anonymised(
    alias_id: str,
    file: UploadFile,
    user: dict = Depends(get_current_user),
    minio: Minio = Depends(minio_client.get_client),
):
    """Accept the anonymised (PHI-free) study ZIP and store it for the dashboard.

    Members are written individually under ``anonymised/{org}/{alias_id}/`` so the
    existing ``GET /studies/{alias_id}/anonymised`` download serves them unchanged.
    """
    org_id = user["org_id"]

    # Stream the upload to a temp file rather than loading all bytes into RAM.
    # A 128 MB ZIP held as `bytes` + `BytesIO` copy would peak at 3× that in memory.
    with tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024) as tmp:
        while True:
            chunk = await file.read(1 << 20)  # 1 MB chunks
            if not chunk:
                break
            tmp.write(chunk)
        tmp.seek(0)
        try:
            zf = zipfile.ZipFile(tmp)
        except zipfile.BadZipFile:
            return _err(422, "body is not a valid ZIP archive")

        written = 0
        with zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = info.filename.rsplit("/", 1)[-1]  # flatten; guard path traversal
                if not name:
                    continue
                key = f"{org_id}/{alias_id}/{name}"
                # Stream each member directly to MinIO — avoids a full in-memory
                # copy of every DICOM file in the ZIP.
                with zf.open(info) as member:
                    minio.put_object(
                        _ANONYMISED_BUCKET, key, member, length=info.file_size,
                        content_type="application/dicom",
                    )
                written += 1

    if written == 0:
        return _err(422, "ZIP contained no files")
    return JSONResponse(status_code=status.HTTP_201_CREATED,
                        content={"alias_id": alias_id, "files_stored": written})


# ── Multipart upload (large studies > 256 MB) ─────────────────────────────────

@router.post("/studies/{alias_id}/upload/initiate")
async def multipart_initiate(
    alias_id: str,
    user: dict = Depends(get_current_user),
    minio: Minio = Depends(minio_client.get_client),
    rdb: _redis.Redis = Depends(redis_client.get_client),
) -> dict:
    """Begin a multipart upload for a large anonymised study ZIP.

    Creates a MinIO multipart upload and stores the upload_id + part etags in
    Valkey so subsequent part and complete calls can reference them.  The
    object key follows the same layout as the single-upload path so the
    dashboard download endpoint requires no changes.

    Returns ``{"upload_id": "<id>"}`` — the CLI passes this on every part call.
    """
    org_id = user["org_id"]
    object_key = f"{org_id}/{alias_id}/{alias_id}.zip"

    upload_id = minio._create_multipart_upload(
        _ANONYMISED_BUCKET,
        object_key,
        headers={"Content-Type": "application/zip"},
    )

    rdb.set(
        _mpu_key(org_id, alias_id),
        json.dumps({"upload_id": upload_id, "object_key": object_key, "parts": []}),
        ex=_MPU_TTL,
    )

    return {"upload_id": upload_id}


@router.post("/studies/{alias_id}/upload/part")
async def multipart_upload_part(
    alias_id: str,
    part_number: int,
    upload_id: str,
    request: Request,
    user: dict = Depends(get_current_user),
    minio: Minio = Depends(minio_client.get_client),
    rdb: _redis.Redis = Depends(redis_client.get_client),
) -> dict:
    """Upload one part of a multipart study ZIP.

    Parts are raw bytes (not multipart/form-data).  Part numbers start at 1.
    MinIO requires each part (except the last) to be >= 5 MB; the CLI sends
    256 MB parts so this is always satisfied.

    Returns ``{"part_number": N, "etag": "<etag>"}`` — the CLI collects these
    for the complete call.
    """
    org_id = user["org_id"]
    key = _mpu_key(org_id, alias_id)
    state_raw = rdb.get(key)
    if state_raw is None:
        return _err(404, "No active multipart upload for this study. Call /upload/initiate first.")

    state = json.loads(state_raw)
    if state["upload_id"] != upload_id:
        return _err(409, "upload_id mismatch — this part belongs to a different upload session.")

    # Read the raw request body (one 256 MB chunk). httpx on the CLI side
    # streams it; FastAPI's Request.body() buffers it here on the gateway.
    # For very large parts this spools to disk via SpooledTemporaryFile on
    # the ASGI layer — acceptable since each part is bounded at 256 MB.
    data = await request.body()
    if not data:
        return _err(422, "Empty part body.")

    etag = minio._upload_part(
        _ANONYMISED_BUCKET,
        state["object_key"],
        data,
        headers=None,
        upload_id=upload_id,
        part_number=part_number,
    )

    state["parts"].append({"part_number": part_number, "etag": etag})
    rdb.set(key, json.dumps(state), ex=_MPU_TTL)

    return {"part_number": part_number, "etag": etag}


@router.post("/studies/{alias_id}/upload/complete")
async def multipart_complete(
    alias_id: str,
    upload_id: str,
    user: dict = Depends(get_current_user),
    minio: Minio = Depends(minio_client.get_client),
    rdb: _redis.Redis = Depends(redis_client.get_client),
) -> JSONResponse:
    """Finalise a multipart upload and unpack the assembled ZIP into MinIO.

    MinIO assembles the parts into one object, then this endpoint unpacks
    the ZIP members under ``anonymised/{org}/{alias_id}/`` — identical to
    what ``POST /anonymised`` does for single-part uploads — so the dashboard
    download endpoint requires no changes.

    The Valkey state key is deleted on success.  On any failure the parts
    remain in MinIO and the upload_id stays valid so the CLI can retry.
    """
    org_id = user["org_id"]
    key = _mpu_key(org_id, alias_id)
    state_raw = rdb.get(key)
    if state_raw is None:
        return _err(404, "No active multipart upload for this study.")

    state = json.loads(state_raw)
    if state["upload_id"] != upload_id:
        return _err(409, "upload_id mismatch.")

    parts_info = sorted(state["parts"], key=lambda p: p["part_number"])
    if not parts_info:
        return _err(422, "No parts uploaded yet.")

    parts = [Part(part_number=p["part_number"], etag=p["etag"]) for p in parts_info]

    minio._complete_multipart_upload(
        _ANONYMISED_BUCKET,
        state["object_key"],
        upload_id,
        parts,
    )

    # Unpack the assembled ZIP into individual DICOM objects — same layout
    # as the single-upload path so the download endpoint is unchanged.
    written = 0
    with tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024) as tmp:
        response = minio.get_object(_ANONYMISED_BUCKET, state["object_key"])
        try:
            for chunk in response.stream(1 << 20):
                tmp.write(chunk)
        finally:
            response.close()
            response.release_conn()
        tmp.seek(0)
        try:
            zf = zipfile.ZipFile(tmp)
        except zipfile.BadZipFile:
            return _err(422, "Assembled object is not a valid ZIP.")
        with zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = info.filename.rsplit("/", 1)[-1]
                if not name:
                    continue
                member_key = f"{org_id}/{alias_id}/{name}"
                with zf.open(info) as member:
                    minio.put_object(
                        _ANONYMISED_BUCKET, member_key, member,
                        length=info.file_size, content_type="application/dicom",
                    )
                written += 1

    # Remove the assembled ZIP — individual DICOM objects are now in place.
    minio.remove_object(_ANONYMISED_BUCKET, state["object_key"])

    rdb.delete(key)

    if written == 0:
        return _err(422, "ZIP contained no files.")
    return JSONResponse(
        status_code=status.HTTP_201_CREATED,
        content={"alias_id": alias_id, "files_stored": written},
    )
