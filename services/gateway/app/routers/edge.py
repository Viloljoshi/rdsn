"""Edge node control-plane endpoints.

    POST /edge/enroll   — exchange a per-org enrollment secret for an edge JWT
    GET  /edge/config   — return the org's anonymisation profiles (edge-authed)

Edge JWTs are signed with a SEPARATE key (``edge_jwt_secret``) and carry
``aud="edge"`` so they cannot be used on user/admin routes (and vice-versa). The
edge generates and holds its OWN vault master key locally — it is never sent here,
which is what keeps central free of any means to re-identify PHI.

Data ingest (POST /edge/studies) and result polling (GET /edge/results) are added
in Units 4 and 5.
"""

import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import jwt
import redis
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from minio import Minio
from pydantic import BaseModel

from shared.queue_names import FORWARD_JOBS
from shared.study_status import StudyStatus

from .. import db, minio_client, redis_client
from ..config import GatewaySettings
from ..dependencies import EDGE_AUDIENCE, _get_settings, require_edge

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/edge", tags=["edge"])

# Modalities held for human review before AI forwarding (mirrors anon_engine).
_PHI_FLAGGED_MODALITIES = frozenset({"US", "SC", "NM"})
# DICOM keyword → studies routing column (mirrors anon_engine).
_ANONYMISED_BUCKET = "anonymised"


def _rule_matches(conditions: list, study_tags: dict) -> bool:
    """AND-logic rule matching (case-insensitive); list values use OR.

    Pure port of anon_engine._rule_matches so the gateway can route edge studies
    on surviving non-PHI tags (Option 1).
    """
    for condition in conditions or []:
        tag = condition.get("tag")
        expected = condition.get("value")
        if not tag or expected is None:
            continue
        actual = study_tags.get(tag)
        if actual is None:
            return False
        if isinstance(expected, list):
            candidates = {str(v).upper() for v in expected if isinstance(v, str)}
            if str(actual).upper() not in candidates:
                return False
        elif str(actual).upper() != str(expected).upper():
            return False
    return True


class EnrollRequest(BaseModel):
    org_id: str
    enroll_secret: str


def _issue_edge_token(edge_id: str, org_id: str, settings: GatewaySettings) -> tuple[str, int]:
    """Sign an edge JWT. Returns (token, expires_in_seconds)."""
    now = datetime.now(tz=timezone.utc)
    expires_in = settings.edge_token_expire_hours * 3600
    payload = {
        "sub": edge_id,
        "edge_id": edge_id,
        "org_id": org_id,
        "role": "edge",
        "aud": EDGE_AUDIENCE,
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": now + timedelta(hours=settings.edge_token_expire_hours),
    }
    return jwt.encode(payload, settings.edge_jwt_secret, algorithm="HS256"), expires_in


@router.post("/enroll")
async def enroll(body: EnrollRequest, settings: GatewaySettings = Depends(_get_settings)) -> dict:
    """Enroll an edge node and issue its edge JWT.

    Validates a per-org enrollment secret (operationally short-TTL / rotated).
    Returns a fresh edge_id and a bounded-lifetime edge token. The edge stores the
    token and generates its own vault master key locally (never uploaded).
    """
    # Feature gating: enrollment is unavailable unless both secrets are configured.
    if not settings.edge_jwt_secret or not settings.edge_enroll_secret:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

    # Constant-time comparison to avoid leaking the secret via timing.
    if not secrets.compare_digest(body.enroll_secret, settings.edge_enroll_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid enrollment secret"
        )

    edge_id = uuid.uuid4().hex
    token, expires_in = _issue_edge_token(edge_id, body.org_id, settings)
    logger.info("edge enrolled: edge_id=%s org=%s", edge_id, body.org_id)
    return {
        "edge_id": edge_id,
        "org_id": body.org_id,
        "edge_token": token,
        "token_type": "Bearer",
        "expires_in": expires_in,
    }


@router.get("/config")
async def get_config(
    edge: dict = Depends(require_edge),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> dict:
    """Return anonymisation profiles for the edge's org (best-effort, for caching).

    The edge defaults to Strict if this is empty/unavailable.
    """
    org_id = edge["org_id"]
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, name, base_profile, tag_actions
            FROM anon_profiles
            WHERE org_id = $1 OR org_id IS NULL OR is_preset = TRUE
            ORDER BY id
            """,
            org_id,
        )
    profiles = [
        {
            "id": r["id"],
            "name": r["name"],
            "base_profile": r["base_profile"],
            "tag_actions": r["tag_actions"],
        }
        for r in rows
    ]
    return {"org_id": org_id, "profiles": profiles}


@router.post("/studies", status_code=status.HTTP_202_ACCEPTED)
async def ingest_study(
    alias_id: str = Form(...),
    alias_study_uid: str = Form(...),
    modality: str = Form(""),
    body_part_examined: str = Form(""),
    study_description: str = Form(""),
    files: list[UploadFile] = File(...),
    edge: dict = Depends(require_edge),
    pool: asyncpg.Pool = Depends(db.get_pool),
    minio: Minio = Depends(minio_client.get_client),
    rdb: redis.Redis = Depends(redis_client.get_client),
) -> dict:
    """Ingest an ALREADY de-identified study from an enrolled edge node.

    Central never anonymises or stores PHI for edge studies: it writes the
    de-identified bytes, inserts a studies row at status='anonymised' with
    study_instance_uid = alias_study_uid (real UID never received) and edge_id set,
    writes NO alias_mappings row, then routes on surviving non-PHI tags and enqueues
    FORWARD_JOBS directly (no central anonymise step, no _dispatch_after_anonymised).

    Idempotent: a re-POST of the same alias is a no-op via the
    studies(org_id, study_instance_uid) unique constraint.
    """
    if not files:
        raise HTTPException(status_code=422, detail="at least one DICOM file is required")

    org_id = edge["org_id"]
    edge_id = edge["edge_id"]

    # ── Write de-identified bytes to MinIO first (orphan self-heals on retry) ──
    for i, upload in enumerate(files):
        raw_name = (upload.filename or "").split("/")[-1].split("\\")[-1]
        object_name = f"{org_id}/{alias_id}/{raw_name or f'{i}.dcm'}"
        # Size via sync seek (do NOT await file.seek with a whence arg).
        upload.file.seek(0, 2)
        size = upload.file.tell()
        upload.file.seek(0)
        minio.put_object(
            _ANONYMISED_BUCKET, object_name, upload.file, length=size,
            content_type="application/dicom",
        )

    # ── Insert the studies row (idempotent) ───────────────────────────────────
    async with pool.acquire() as conn:
        inserted = await conn.fetchrow(
            """
            INSERT INTO studies (
                org_id, study_instance_uid, alias_id, alias_study_uid, status,
                files_received, modality, body_part_examined, study_description, edge_id
            )
            VALUES ($1, $2, $3::uuid, $4, $5, $6, $7, $8, $9, $10)
            ON CONFLICT (org_id, study_instance_uid) DO NOTHING
            RETURNING id
            """,
            org_id, alias_study_uid, alias_id, alias_study_uid, StudyStatus.anonymised,
            len(files), modality or None, body_part_examined or None,
            study_description or None, edge_id,
        )

    if inserted is None:
        logger.info("edge ingest: alias_id=%s already ingested (idempotent no-op)", alias_id)
        return {"alias_id": alias_id, "status": "already_ingested"}

    # ── Route on surviving (non-PHI) tags and dispatch ────────────────────────
    study_tags = {
        "Modality": modality or None,
        "BodyPartExamined": body_part_examined or None,
        "StudyDescription": study_description or None,
        # Stripped at the edge — rules on these cannot match (Option 1 limitation).
        "ReferringPhysicianName": None,
        "InstitutionName": None,
    }

    async with pool.acquire() as conn:
        rules = await conn.fetch(
            """
            SELECT id, destination_id, conditions
            FROM routing_rules
            WHERE org_id = $1 AND enabled = TRUE
            ORDER BY priority ASC
            """,
            org_id,
        )

    matched_rule_id = matched_destination_id = None
    for rule in rules:
        if _rule_matches(rule["conditions"] or [], study_tags):
            matched_rule_id = rule["id"]
            matched_destination_id = rule["destination_id"]
            break

    new_status = StudyStatus.anonymised
    if matched_rule_id is not None and matched_destination_id is not None:
        if modality and modality.upper() in _PHI_FLAGGED_MODALITIES:
            new_status = StudyStatus.pending_review
        else:
            new_status = StudyStatus.forwarding
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE studies
                SET status = $1, matched_rule_id = $2, matched_destination_id = $3,
                    updated_at = now()
                WHERE org_id = $4 AND study_instance_uid = $5 AND status = $6
                """,
                new_status, matched_rule_id, matched_destination_id,
                org_id, alias_study_uid, StudyStatus.anonymised,
            )
        if new_status == StudyStatus.forwarding:
            rdb.rpush(FORWARD_JOBS, _forward_payload(org_id, alias_id, matched_destination_id))

    logger.info(
        "edge ingest: alias_id=%s org=%s edge=%s status=%s rule=%s dest=%s files=%d",
        alias_id, org_id, edge_id, new_status, matched_rule_id, matched_destination_id, len(files),
    )
    return {
        "alias_id": alias_id,
        "status": new_status,
        "matched_rule_id": matched_rule_id,
        "matched_destination_id": matched_destination_id,
    }


def _forward_payload(org_id: str, alias_id: str, destination_id: int) -> str:
    import json
    return json.dumps({"org_id": org_id, "alias_id": alias_id, "destination_id": destination_id})
