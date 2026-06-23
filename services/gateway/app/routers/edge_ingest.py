"""Edge-ingest endpoints — the platform's only inputs from edge proxies.

In the edge-anonymisation architecture the platform never receives raw DICOM and
never sees PHI. Edge agents anonymise locally, keep the PHI vault locally, and
push **only**:

  * ``POST /edge/studies/status``            — study status + non-PHI metadata
  * ``POST /edge/studies/{alias_id}/anonymised`` — the anonymised (PHI-free) ZIP

Both are JWT-protected (the per-site edge token carries ``org_id``). Studies are
keyed by the edge-generated ``alias_study_uid`` (an anonymised DICOM UID, not
PHI); ``alias_id`` is the public identifier the dashboard shows. The anonymised
files land in the same MinIO layout the dashboard already serves from
(``anonymised/{org}/{alias_id}/...``), so no dashboard change is needed.
"""

from __future__ import annotations

import io
import tempfile
import zipfile

import asyncpg
from fastapi import APIRouter, Depends, UploadFile, status
from fastapi.responses import JSONResponse
from minio import Minio
from pydantic import BaseModel, Field
from shared.event_publisher import publish_study_status

from .. import db, minio_client
from ..dependencies import get_current_user

router = APIRouter(prefix="/edge", dependencies=[Depends(get_current_user)])

_ANONYMISED_BUCKET = "anonymised"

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
