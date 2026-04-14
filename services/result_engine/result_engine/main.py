"""Result Engine entry point.

Standalone blocking worker. Runs two consumer loops in parallel threads:

  1. REIDENTIFY_JOBS — re-injects original PHI into AI vendor results (gateway upload path).
  2. RESULT_INGEST_JOBS — re-identifies AI result SOPs and optionally C-STOREs to hospital PACS.

Job payload for REIDENTIFY_JOBS (enqueued by gateway POST /results/{alias_id}):
    {"org_id": ..., "alias_id": ..., "result_key": ..., "is_dicom": bool}

Job payload for RESULT_INGEST_JOBS (see result_ingest module docstring).

Usage (Docker CMD):
    python -m result_engine.main
"""

import contextlib
import io
import json
import logging
import threading

import psycopg2
import redis
from minio import Minio
from prometheus_client import start_http_server

from shared.event_publisher import publish_study_status
from shared.logging import configure_logging
from shared.queue_names import (
    REIDENTIFY_JOBS,
    REIDENTIFY_JOBS_PROCESSING,
    RESULT_INGEST_JOBS,
    RESULT_INGEST_JOBS_PROCESSING,
)
from shared.study_status import StudyStatus

from .audit_client import AuditClient
from .config import ResultEngineSettings
from .ledger_client import LedgerClient
from .reidentify import reidentify_dicom
from .result_ingest import process_result_ingest_job

logger = logging.getLogger(__name__)

# Terminal statuses: orphaned jobs whose study is in one of these need no re-queue.
_COMPLETED_STATUSES = frozenset({
    StudyStatus.ai_completed,
    StudyStatus.restored,
    StudyStatus.forwarding_failed,
    StudyStatus.blocked,
})


# ── Database helpers ──────────────────────────────────────────────────────────


def _get_study_status(conn, org_id: str, alias_id: str) -> str | None:
    """Return the current status string for the study, or None if not found."""
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT status FROM studies WHERE org_id = %s AND alias_id = %s::uuid",
                (org_id, alias_id),
            )
            row = cur.fetchone()
    return row[0] if row else None


def _update_reidentifying(conn, org_id: str, alias_id: str) -> bool:
    """Transition status from results_received → reidentifying.

    Returns True if the row was updated (exactly 1 row affected).
    """
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE studies
                SET status = %s, updated_at = now()
                WHERE org_id = %s AND alias_id = %s::uuid AND status = %s
                """,
                (StudyStatus.reidentifying, org_id, alias_id, StudyStatus.results_received),
            )
            return cur.rowcount == 1


def _update_ai_completed(conn, org_id: str, alias_id: str) -> None:
    """Transition status from reidentifying → ai_completed."""
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE studies
                SET status = %s, updated_at = now()
                WHERE org_id = %s AND alias_id = %s::uuid AND status = %s
                """,
                (StudyStatus.ai_completed, org_id, alias_id, StudyStatus.reidentifying),
            )
            if cur.rowcount != 1:
                raise RuntimeError(
                    f"_update_ai_completed expected 1 updated row for alias_id={alias_id!r} "
                    f"(org={org_id!r}) but got {cur.rowcount} — "
                    "expected status='reidentifying', may have been modified concurrently"
                )


# ── Orphan recovery ───────────────────────────────────────────────────────────


def _recover_orphaned_jobs(redis_client, db_factory, org_id: str) -> None:
    processing = redis_client.lrange(REIDENTIFY_JOBS_PROCESSING, 0, -1)
    if not processing:
        return

    logger.info("Orphan recovery: found %d entries in reidentify_jobs_processing", len(processing))

    for raw_job in processing:
        try:
            job = json.loads(raw_job)
            alias_id = job.get("alias_id", "")

            with contextlib.closing(db_factory()) as conn:
                status = _get_study_status(conn, org_id, alias_id)

            if status is None:
                logger.warning("Orphan: no DB row for alias_id=%s — re-queuing", alias_id)
                redis_client.lpush(REIDENTIFY_JOBS, raw_job)
                redis_client.lrem(REIDENTIFY_JOBS_PROCESSING, 1, raw_job)
            elif status in _COMPLETED_STATUSES:
                logger.info("Orphan: alias_id=%s already at status=%s — removing from queue", alias_id, status)
                redis_client.lrem(REIDENTIFY_JOBS_PROCESSING, 1, raw_job)
            else:
                logger.info("Orphan: alias_id=%s at status=%s — re-queuing", alias_id, status)
                redis_client.lpush(REIDENTIFY_JOBS, raw_job)
                redis_client.lrem(REIDENTIFY_JOBS_PROCESSING, 1, raw_job)

        except Exception:
            logger.exception("Orphan recovery failed for raw_job=%r", raw_job)


# ── Job processing ────────────────────────────────────────────────────────────


def _process_job(
    raw_job: bytes,
    settings: ResultEngineSettings,
    minio_client,
    redis_client,
    db_factory,
    ledger_client: LedgerClient,
    audit_client: AuditClient,
) -> None:
    job = json.loads(raw_job)
    org_id = job["org_id"]
    alias_id = job["alias_id"]
    result_key = job["result_key"]
    is_dicom = job["is_dicom"]

    logger.info(
        "Processing reidentify_job: org=%s alias_id=%s result_key=%s is_dicom=%s",
        org_id, alias_id, result_key, is_dicom,
    )

    # ── Transition results_received → reidentifying ───────────────────────────
    with contextlib.closing(db_factory()) as conn:
        advanced = _update_reidentifying(conn, org_id, alias_id)

    if not advanced:
        logger.info(
            "alias_id=%s not in 'results_received' state — skipping stale job", alias_id
        )
        redis_client.lrem(REIDENTIFY_JOBS_PROCESSING, 1, raw_job)
        return

    # ── Look up study_instance_uid for event publishing ───────────────────────
    try:
        with contextlib.closing(db_factory()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT study_instance_uid FROM studies WHERE org_id = %s AND alias_id = %s::uuid",
                    (org_id, alias_id),
                )
                uid_row = cur.fetchone()
        study_instance_uid_val = uid_row[0] if uid_row else None
    except Exception:
        logger.exception("Failed to look up study_instance_uid for alias_id=%s", alias_id)
        study_instance_uid_val = None

    # ── Fetch result from MinIO ───────────────────────────────────────────────
    response = minio_client.get_object("results", result_key)
    try:
        result_bytes = response.read()
    finally:
        response.close()
        response.release_conn()

    # ── Re-identify: inject PHI back into DICOM result ────────────────────────
    ext = "dcm" if is_dicom else "bin"
    dest_key = f"processed/{org_id}/{alias_id}/ai_result.{ext}"

    if is_dicom:
        phi_tags = ledger_client.lookup(org_id=org_id, alias_id=alias_id)
        output_bytes = reidentify_dicom(result_bytes, phi_tags)
        content_type = "application/dicom"
    else:
        # Non-DICOM result (e.g. JSON report, PDF) — store as-is, no PHI to inject
        output_bytes = result_bytes
        content_type = "application/octet-stream"

    # ── Write to MinIO processed bucket ──────────────────────────────────────
    minio_client.put_object(
        "processed",
        dest_key,
        io.BytesIO(output_bytes),
        length=len(output_bytes),
        content_type=content_type,
    )
    logger.info(
        "Re-identified result stored: alias_id=%s key=%s is_dicom=%s bytes=%d",
        alias_id, dest_key, is_dicom, len(output_bytes),
    )

    # ── Advance status to ai_completed ────────────────────────────────────────
    with contextlib.closing(db_factory()) as conn:
        _update_ai_completed(conn, org_id, alias_id)
    logger.info("Study alias_id=%s ai_completed", alias_id)

    publish_study_status(
        study_instance_uid=study_instance_uid_val,
        alias_id=alias_id,
        org_id=org_id,
        status=StudyStatus.ai_completed,
    )

    # ── Record audit event ────────────────────────────────────────────────────
    audit_client.record(
        event_type="study_ai_completed",
        org_id=org_id,
        alias_id=alias_id,
        actor="result-engine",
        outcome="success",
        metadata={"result_key": dest_key, "is_dicom": is_dicom},
    )

    # ── Remove from processing queue ─────────────────────────────────────────
    removed = redis_client.lrem(REIDENTIFY_JOBS_PROCESSING, 1, raw_job)
    if removed == 0:
        logger.warning("LREM found 0 matches for reidentify_job — may have been double-removed")


# ── Main loop ─────────────────────────────────────────────────────────────────


def run_loop(
    settings: ResultEngineSettings,
    minio_client,
    redis_client,
    db_factory,
    ledger_client: LedgerClient,
    audit_client: AuditClient,
) -> None:
    _recover_orphaned_jobs(redis_client, db_factory, settings.org_id)
    logger.info("Result Engine ready — waiting for jobs on reidentify_jobs")

    while True:
        raw_job = redis_client.blmove(
            REIDENTIFY_JOBS,
            REIDENTIFY_JOBS_PROCESSING,
            timeout=settings.blmove_timeout,
            src="LEFT",
            dest="RIGHT",
        )
        if raw_job is None:
            continue

        try:
            _process_job(
                raw_job, settings, minio_client, redis_client,
                db_factory, ledger_client, audit_client,
            )
        except Exception:
            logger.exception(
                "Reidentify job failed — job remains in reidentify_jobs_processing. raw_job=%r",
                raw_job,
            )


def _recover_result_ingest_orphans(redis_client, db_factory) -> None:
    """Re-queue any jobs stuck in result_ingest_jobs_processing from a prior crash."""
    processing = redis_client.lrange(RESULT_INGEST_JOBS_PROCESSING, 0, -1)
    if not processing:
        return

    logger.info(
        "Result ingest orphan recovery: found %d entries in %s",
        len(processing), RESULT_INGEST_JOBS_PROCESSING,
    )

    for raw_job in processing:
        try:
            job = json.loads(raw_job)
            alias_id = job.get("alias_id", "<unknown>")
            logger.info("Orphan result_ingest_job: alias_id=%s — re-queuing", alias_id)
            redis_client.lpush(RESULT_INGEST_JOBS, raw_job)
            redis_client.lrem(RESULT_INGEST_JOBS_PROCESSING, 1, raw_job)
        except Exception:
            logger.exception("Result ingest orphan recovery failed for raw_job=%r", raw_job)


def run_result_ingest_loop(
    settings: ResultEngineSettings,
    minio_client,
    redis_client,
    db_factory,
    ledger_client: LedgerClient,
    audit_client: AuditClient,
) -> None:
    """Blocking loop that consumes RESULT_INGEST_JOBS via BLMOVE."""
    _recover_result_ingest_orphans(redis_client, db_factory)
    logger.info("Result Ingest loop ready — waiting for jobs on %s", RESULT_INGEST_JOBS)

    while True:
        raw_job = redis_client.blmove(
            RESULT_INGEST_JOBS,
            RESULT_INGEST_JOBS_PROCESSING,
            timeout=settings.blmove_timeout,
            src="LEFT",
            dest="RIGHT",
        )
        if raw_job is None:
            continue

        try:
            job = json.loads(raw_job)
            process_result_ingest_job(
                job,
                db_factory=db_factory,
                minio_client=minio_client,
                redis_client=redis_client,
                settings=settings,
                ledger_client=ledger_client,
                audit_client=audit_client,
            )
        except Exception:
            logger.exception(
                "Result ingest job failed — job remains in %s. raw_job=%r",
                RESULT_INGEST_JOBS_PROCESSING,
                raw_job,
            )
        else:
            # Remove successfully processed job from the processing queue.
            removed = redis_client.lrem(RESULT_INGEST_JOBS_PROCESSING, 1, raw_job)
            if removed == 0:
                logger.warning(
                    "LREM found 0 matches in %s — may have been double-removed",
                    RESULT_INGEST_JOBS_PROCESSING,
                )


def main() -> None:
    settings = ResultEngineSettings()
    configure_logging(level=settings.log_level, service_name=settings.service_name)

    start_http_server(settings.metrics_port)
    logger.info("Prometheus metrics available on port %d", settings.metrics_port)

    minio = Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=settings.minio_secure,
    )

    redis_pool = redis.ConnectionPool.from_url(settings.redis_url, decode_responses=False)
    rdb = redis.Redis(connection_pool=redis_pool)

    def db_factory():
        return psycopg2.connect(settings.database_url)

    ledger_client = LedgerClient(base_url=settings.secure_ledger_url)
    audit_client = AuditClient(base_url=settings.audit_log_url)

    try:
        # Run the result ingest loop in a daemon thread alongside the main reidentify loop.
        ingest_thread = threading.Thread(
            target=run_result_ingest_loop,
            args=(settings, minio, rdb, db_factory, ledger_client, audit_client),
            name="result-ingest-worker",
            daemon=True,
        )
        ingest_thread.start()
        logger.info("Result ingest worker thread started")

        # Main thread runs the existing reidentify loop.
        run_loop(settings, minio, rdb, db_factory, ledger_client, audit_client)
    finally:
        ledger_client.close()
        audit_client.close()


if __name__ == "__main__":
    main()
