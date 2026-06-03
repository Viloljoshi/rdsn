"""Forward Engine entry point.

Standalone blocking worker. Consumes forward_jobs from Valkey via BLMOVE,
reads anonymised DICOM files from MinIO, and sends them to AI vendor
destinations via DICOMweb STOW-RS, REST API, or C-STORE SCU.

Job payload:
    {
        "org_id": str,
        "alias_id": str,
        "destination_id": int,
        "retry_count": int  # absent on first attempt; incremented on re-enqueue
    }

Usage (Docker CMD):
    python -m forward_engine.main
"""

import base64
import contextlib
import io
import json
import logging
import time

import httpx
import psycopg2
import pydicom
import redis
from minio import Minio
from prometheus_client import start_http_server

from shared.crypto import decrypt_phi
from shared.logging import configure_logging
from shared.queue_names import FORWARD_JOBS, FORWARD_JOBS_PROCESSING
from shared.study_status import StudyStatus
from shared.validation import assess_phi_tags

from .audit_client import AuditClient
from .config import ForwardEngineSettings
from .egress import send_cstore, send_dicomweb

logger = logging.getLogger(__name__)

# Statuses considered "already completed" by a prior forward_engine run —
# these must never be re-queued on restart.
_COMPLETED_STATUSES = frozenset({
    StudyStatus.forwarded,
    StudyStatus.results_received,
    StudyStatus.reidentifying,
    StudyStatus.ai_completed,
    StudyStatus.forwarding_failed,
    # Also terminal statuses from other branches:
    StudyStatus.pending_review,
    StudyStatus.blocked,
    StudyStatus.restored,
})


# ── Database helpers ──────────────────────────────────────────────────────────


def _load_destination(conn, destination_id: int, org_id: str, encryption_key: bytes) -> dict | None:
    """Load AI destination config from DB and decrypt credentials.

    Returns a dict with all destination fields, plus decrypted 'credentials'
    and 'webhook_secret' string fields. Returns None if not found.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, name, protocol, endpoint_url, ae_title, host, port,
                   encrypted_credentials, credentials_nonce,
                   retry_max, retry_backoff_seconds, result_timeout_hours,
                   return_method, tls_required, enabled
            FROM ai_destinations
            WHERE id = %s AND org_id = %s AND enabled = TRUE
            """,
            (destination_id, org_id),
        )
        row = cur.fetchone()

    if row is None:
        return None

    (
        dest_id, name, protocol, endpoint_url, ae_title, host, port,
        enc_creds, creds_nonce,
        retry_max, retry_backoff_seconds, result_timeout_hours,
        return_method, tls_required, enabled,
    ) = row

    credentials: str | None = None
    if enc_creds and creds_nonce:
        try:
            credentials = decrypt_phi(bytes(enc_creds), bytes(creds_nonce), encryption_key).decode()
        except Exception:
            logger.exception(
                "Failed to decrypt credentials for destination_id=%d — "
                "forwarding without credentials",
                destination_id,
            )

    return {
        "id": dest_id,
        "name": name,
        "protocol": protocol,
        "endpoint_url": endpoint_url,
        "ae_title": ae_title,
        "host": host,
        "port": port,
        "credentials": credentials,
        "retry_max": retry_max,
        "retry_backoff_seconds": retry_backoff_seconds,
        "result_timeout_hours": result_timeout_hours,
        "return_method": return_method,
        "tls_required": tls_required,
    }


def _check_forwarding_status(conn, org_id: str, alias_id: str) -> bool:
    """Return True if the study is still in 'forwarding' status."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT status FROM studies WHERE org_id = %s AND alias_id = %s::uuid",
            (org_id, alias_id),
        )
        row = cur.fetchone()
    return row is not None and row[0] == StudyStatus.forwarding


def _update_forwarded(conn, org_id: str, alias_id: str) -> None:
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE studies
                SET status = %s, updated_at = now()
                WHERE org_id = %s AND alias_id = %s::uuid AND status = %s
                """,
                (StudyStatus.forwarded, org_id, alias_id, StudyStatus.forwarding),
            )


def _update_forwarding_failed(conn, org_id: str, alias_id: str) -> None:
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE studies
                SET status = %s, updated_at = now()
                WHERE org_id = %s AND alias_id = %s::uuid
                """,
                (StudyStatus.forwarding_failed, org_id, alias_id),
            )


def _load_rule_assurance(conn, org_id: str, alias_id: str) -> tuple[bool, str | None]:
    """Return (assurance_enabled, alert_webhook) for the rule matched to this study.

    Returns (False, None) if no matched rule exists (rule deleted or no rule_id).
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT r.assurance_enabled, r.assurance_alert_webhook
            FROM routing_rules r
            JOIN studies s ON s.matched_rule_id = r.id
            WHERE s.org_id = %s AND s.alias_id = %s::uuid
            """,
            (org_id, alias_id),
        )
        row = cur.fetchone()

    if row is None:
        return (False, None)
    return (row[0], row[1])


def _update_blocked(conn, org_id: str, alias_id: str) -> None:
    """Transition study status to 'blocked' from 'forwarding'."""
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE studies
                SET status = %s, updated_at = now()
                WHERE org_id = %s AND alias_id = %s::uuid AND status = %s
                """,
                (StudyStatus.blocked, org_id, alias_id, StudyStatus.forwarding),
            )


def _fire_assurance_alert(webhook_url: str, payload: dict) -> None:
    """POST assurance violation alert to webhook_url. Fire-and-forget; never raises."""
    try:
        with httpx.Client(timeout=3.0) as client:
            client.post(webhook_url, json=payload)
    except Exception:
        logger.warning("Failed to fire assurance alert to %s", webhook_url)


def _extract_sop_uid(dcm_bytes: bytes) -> str:
    """Return SOPInstanceUID from DICOM bytes, or 'unknown' on any error."""
    try:
        ds = pydicom.dcmread(io.BytesIO(dcm_bytes), stop_before_pixels=True)
        return str(ds.SOPInstanceUID) if hasattr(ds, "SOPInstanceUID") else "unknown"
    except Exception:
        return "unknown"


# ── Orphan recovery ───────────────────────────────────────────────────────────


def _recover_orphaned_jobs(redis_client, db_factory, org_id: str) -> None:
    processing = redis_client.lrange(FORWARD_JOBS_PROCESSING, 0, -1)
    if not processing:
        return

    logger.info(
        "Orphan recovery: found %d entries in forward_jobs_processing", len(processing)
    )

    for raw_job in processing:
        try:
            job = json.loads(raw_job)
            alias_id = job.get("alias_id", "")

            with contextlib.closing(db_factory()) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT status FROM studies WHERE org_id = %s AND alias_id = %s::uuid",
                        (org_id, alias_id),
                    )
                    row = cur.fetchone()

            if row is None:
                logger.warning("Orphan: no DB row for alias_id=%s — re-queuing", alias_id)
                redis_client.lpush(FORWARD_JOBS, raw_job)
                redis_client.lrem(FORWARD_JOBS_PROCESSING, 1, raw_job)
            elif row[0] in _COMPLETED_STATUSES:
                logger.info(
                    "Orphan: alias_id=%s already at terminal/completed status=%s — removing",
                    alias_id,
                    row[0],
                )
                redis_client.lrem(FORWARD_JOBS_PROCESSING, 1, raw_job)
            else:
                logger.info(
                    "Orphan: alias_id=%s at status=%s — re-queuing", alias_id, row[0]
                )
                redis_client.lpush(FORWARD_JOBS, raw_job)
                redis_client.lrem(FORWARD_JOBS_PROCESSING, 1, raw_job)

        except Exception:
            logger.exception("Orphan recovery failed for raw_job=%r", raw_job)


# ── Job processing ────────────────────────────────────────────────────────────


def _download_anonymised_files(minio_client, org_id: str, alias_id: str) -> list[bytes]:
    """Download all anonymised DICOM files for this study from MinIO."""
    prefix = f"{org_id}/{alias_id}/"
    objects = list(minio_client.list_objects("anonymised", prefix=prefix, recursive=True))
    if not objects:
        return []

    files: list[bytes] = []
    for obj in objects:
        response = minio_client.get_object("anonymised", obj.object_name)
        try:
            files.append(response.read())
        finally:
            response.close()
            response.release_conn()

    return files


def _download_original_files(minio_client, org_id: str, study_uid: str) -> list[bytes]:
    """Download all original DICOM files for this study from MinIO.

    Used in verify mode: the originals are forwarded as received because the
    sending PACS is responsible for anonymisation and the PHI check passed.
    """
    prefix = f"{org_id}/{study_uid}/"
    objects = list(minio_client.list_objects("originals", prefix=prefix, recursive=True))
    if not objects:
        return []

    files: list[bytes] = []
    for obj in objects:
        response = minio_client.get_object("originals", obj.object_name)
        try:
            files.append(response.read())
        finally:
            response.close()
            response.release_conn()

    return files


def _process_forward_job(
    job: dict,
    raw_job: bytes,
    settings: ForwardEngineSettings,
    minio_client,
    redis_client,
    db_factory,
    audit_client: AuditClient,
    encryption_key: bytes,
) -> None:
    org_id = job["org_id"]
    alias_id = job["alias_id"]
    destination_id = job["destination_id"]
    retry_count = job.get("retry_count", 0)
    # verify_mode=True means the anon_engine already verified the originals are
    # clean and is forwarding them as-is. study_uid is only present when
    # verify_mode=True — it locates the originals bucket prefix.
    verify_mode: bool = job.get("verify_mode", False)
    study_uid: str | None = job.get("study_uid")

    logger.info(
        "Processing forward_job: org=%s alias_id=%s destination_id=%d retry=%d verify_mode=%s",
        org_id,
        alias_id,
        destination_id,
        retry_count,
        verify_mode,
    )

    # ── Load destination config ───────────────────────────────────────────────
    with contextlib.closing(db_factory()) as conn:
        dest = _load_destination(conn, destination_id, org_id, encryption_key)

    if dest is None:
        logger.error(
            "Destination destination_id=%d not found or disabled for org=%s — "
            "marking forwarding_failed",
            destination_id,
            org_id,
        )
        with contextlib.closing(db_factory()) as conn:
            _update_forwarding_failed(conn, org_id, alias_id)
        redis_client.lrem(FORWARD_JOBS_PROCESSING, 1, raw_job)
        return

    retry_max = dest["retry_max"]

    # ── Verify study is still in 'forwarding' status ──────────────────────────
    with contextlib.closing(db_factory()) as conn:
        if not _check_forwarding_status(conn, org_id, alias_id):
            logger.info(
                "alias_id=%s is no longer in 'forwarding' status — skipping stale job",
                alias_id,
            )
            redis_client.lrem(FORWARD_JOBS_PROCESSING, 1, raw_job)
            return

    # ── Download files from MinIO ─────────────────────────────────────────────
    # verify_mode: read from originals/ using study_uid (PHI check already passed)
    # standard:    read from anonymised/ using alias_id
    if verify_mode:
        if not study_uid:
            logger.error(
                "verify_mode job for alias_id=%s is missing study_uid — cannot forward",
                alias_id,
            )
            _handle_failure(
                job, raw_job, org_id, alias_id, retry_count, retry_max,
                dest["retry_backoff_seconds"], redis_client, db_factory,
                audit_client, dest["name"], dest["protocol"], "verify_mode_missing_study_uid",
            )
            return
        files = _download_original_files(minio_client, org_id, study_uid)
        if not files:
            logger.warning(
                "verify_mode: no original files found for org=%s study_uid=%s alias_id=%s — cannot forward",
                org_id, study_uid, alias_id,
            )
            _handle_failure(
                job, raw_job, org_id, alias_id, retry_count, retry_max,
                dest["retry_backoff_seconds"], redis_client, db_factory,
                audit_client, dest["name"], dest["protocol"], "no_files_in_minio",
            )
            return
        logger.info(
            "verify_mode: forwarding %d original file(s) for org=%s alias_id=%s",
            len(files), org_id, alias_id,
        )
    else:
        files = _download_anonymised_files(minio_client, org_id, alias_id)
        if not files:
            logger.warning(
                "No anonymised files found for alias_id=%s — cannot forward", alias_id
            )
            _handle_failure(
                job, raw_job, org_id, alias_id, retry_count, retry_max,
                dest["retry_backoff_seconds"], redis_client, db_factory,
                audit_client, dest["name"], dest["protocol"], "no_files_in_minio",
            )
            return

    # ── Assurance gate (standard path only) ──────────────────────────────────
    # verify_mode jobs have already passed the PHI check in anon_engine — skip.
    if not verify_mode:
        with contextlib.closing(db_factory()) as conn:
            assurance_enabled, alert_url = _load_rule_assurance(conn, org_id, alias_id)
        if assurance_enabled:
            violations_by_sop: dict[str, list[str]] = {}
            warnings_metadata: dict[str, dict] = {}
            for sop_bytes in files:
                try:
                    result = assess_phi_tags(sop_bytes, strict=False)
                except Exception:
                    # Treat unreadable or invalid DICOM as a violation to be safe
                    sop_uid = _extract_sop_uid(sop_bytes)
                    violations_by_sop[sop_uid] = ["InvalidDicom"]
                    continue
                sop_uid = _extract_sop_uid(sop_bytes)
                if result.violations:
                    violations_by_sop[sop_uid] = result.violations
                if result.warnings or result.private_tag_groups:
                    warnings_metadata[sop_uid] = {
                        "warnings": result.warnings,
                        "private_tags": result.private_tag_groups,
                    }
            if violations_by_sop:
                with contextlib.closing(db_factory()) as conn:
                    _update_blocked(conn, org_id, alias_id)
                audit_client.record(
                    event_type="assurance_blocked",
                    org_id=org_id,
                    alias_id=alias_id,
                    actor="forward_engine",
                    outcome="failure",
                    metadata={
                        "violations_by_sop": violations_by_sop,
                        "warnings": warnings_metadata,
                        "destination_name": dest["name"],
                    },
                )
                if alert_url:
                    try:
                        _fire_assurance_alert(alert_url, {
                            "alias_id": alias_id,
                            "org_id": org_id,
                            "destination_name": dest["name"],
                            "violations_by_sop": violations_by_sop,
                            "summary": (
                                f"Study blocked: PHI found in {len(violations_by_sop)} SOP instance(s)"
                            ),
                        })
                    except Exception:
                        logger.warning("Assurance alert dispatch failed for alias_id=%s", alias_id)
                redis_client.lrem(FORWARD_JOBS_PROCESSING, 1, raw_job)
                logger.warning(
                    "Assurance gate BLOCKED study org=%s alias_id=%s — PHI found in %d SOP(s): %s",
                    org_id, alias_id, len(violations_by_sop), list(violations_by_sop.values())[:3],
                )
                return
            else:
                audit_client.record(
                    event_type="assurance_passed",
                    org_id=org_id,
                    alias_id=alias_id,
                    actor="forward_engine",
                    outcome="success",
                    metadata={"warnings": warnings_metadata} if warnings_metadata else None,
                )
                logger.info("Assurance gate PASSED study org=%s alias_id=%s", org_id, alias_id)

    # ── Send via configured protocol ──────────────────────────────────────────
    try:
        protocol = dest["protocol"]
        if protocol == "dicomweb":
            send_dicomweb(files, dest["endpoint_url"], dest["credentials"])
        elif protocol == "cstore":
            send_cstore(files, dest["ae_title"], dest["host"], dest["port"])
        else:
            raise RuntimeError(f"Unknown protocol: {protocol!r}")
    except Exception as exc:
        logger.exception(
            "Forward failed: org=%s alias_id=%s destination=%s protocol=%s retry=%d/%d",
            org_id,
            alias_id,
            dest["name"],
            dest["protocol"],
            retry_count,
            retry_max,
        )
        _handle_failure(
            job, raw_job, org_id, alias_id, retry_count, retry_max,
            dest["retry_backoff_seconds"], redis_client, db_factory,
            audit_client, dest["name"], dest["protocol"], str(exc),
        )
        return

    # ── Success ───────────────────────────────────────────────────────────────
    with contextlib.closing(db_factory()) as conn:
        _update_forwarded(conn, org_id, alias_id)

    audit_client.record(
        event_type="study_forwarded",
        org_id=org_id,
        alias_id=alias_id,
        actor="forward-engine",
        outcome="success",
        metadata={
            "destination_id": destination_id,
            "destination_name": dest["name"],
            "protocol": dest["protocol"],
            "files_sent": len(files),
            "retry_count": retry_count,
        },
    )

    removed = redis_client.lrem(FORWARD_JOBS_PROCESSING, 1, raw_job)
    if removed == 0:
        logger.warning("LREM found 0 matches for forward_job — may have been double-removed")

    logger.info(
        "Forward success: alias_id=%s → forwarded via %s to %s",
        alias_id,
        dest["protocol"],
        dest["name"],
    )


def _handle_failure(
    job: dict,
    raw_job: bytes,
    org_id: str,
    alias_id: str,
    retry_count: int,
    retry_max: int,
    retry_backoff_seconds: int,
    redis_client,
    db_factory,
    audit_client: AuditClient,
    destination_name: str,
    protocol: str,
    error_detail: str,
) -> None:
    redis_client.lrem(FORWARD_JOBS_PROCESSING, 1, raw_job)

    if retry_count < retry_max:
        new_retry = retry_count + 1
        logger.info(
            "Scheduling retry %d/%d for alias_id=%s (backoff=%ds)",
            new_retry,
            retry_max,
            alias_id,
            retry_backoff_seconds,
        )
        if retry_backoff_seconds > 0:
            time.sleep(retry_backoff_seconds)

        new_job = dict(job)
        new_job["retry_count"] = new_retry
        redis_client.rpush(FORWARD_JOBS, json.dumps(new_job))
    else:
        logger.error(
            "Retries exhausted (%d/%d) for alias_id=%s — marking forwarding_failed",
            retry_count,
            retry_max,
            alias_id,
        )
        with contextlib.closing(db_factory()) as conn:
            _update_forwarding_failed(conn, org_id, alias_id)

        audit_client.record(
            event_type="study_forwarding_failed",
            org_id=org_id,
            alias_id=alias_id,
            actor="forward-engine",
            outcome="failure",
            metadata={
                "destination_name": destination_name,
                "protocol": protocol,
                "retry_count": retry_count,
                "error": error_detail,
            },
        )


# ── Main loop ─────────────────────────────────────────────────────────────────


def run_loop(
    settings: ForwardEngineSettings,
    minio_client,
    redis_client,
    db_factory,
    audit_client: AuditClient,
    encryption_key: bytes,
) -> None:
    _recover_orphaned_jobs(redis_client, db_factory, settings.org_id)
    logger.info("Forward Engine ready — waiting for jobs on forward_jobs")

    while True:
        raw_job = redis_client.blmove(
            FORWARD_JOBS,
            FORWARD_JOBS_PROCESSING,
            timeout=settings.blmove_timeout,
            src="LEFT",
            dest="RIGHT",
        )
        if raw_job is None:
            continue

        try:
            job = json.loads(raw_job)
            _process_forward_job(
                job, raw_job, settings, minio_client, redis_client,
                db_factory, audit_client, encryption_key,
            )
        except Exception:
            logger.exception(
                "Forward job failed — job remains in forward_jobs_processing. raw_job=%r",
                raw_job,
            )


def main() -> None:
    settings = ForwardEngineSettings()
    configure_logging(level=settings.log_level, service_name=settings.service_name)

    start_http_server(settings.metrics_port)
    logger.info("Prometheus metrics available on port %d", settings.metrics_port)

    encryption_key = base64.b64decode(settings.credentials_encryption_key)

    minio_client = Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=settings.minio_secure,
    )

    redis_pool = redis.ConnectionPool.from_url(settings.redis_url, decode_responses=False)
    redis_client = redis.Redis(connection_pool=redis_pool)

    def db_factory():
        return psycopg2.connect(settings.database_url)

    audit_client = AuditClient(base_url=settings.audit_log_url)

    try:
        run_loop(settings, minio_client, redis_client, db_factory, audit_client, encryption_key)
    finally:
        audit_client.close()


if __name__ == "__main__":
    main()
