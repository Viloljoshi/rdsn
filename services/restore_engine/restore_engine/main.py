"""Restore Engine entry point.

Standalone blocking worker. Consumes restore_jobs from Valkey via BLMOVE,
re-injects original PHI into processed DICOM, writes the restored file to
MinIO, and updates study status to 'restored'.

Job payload (ZIP path — current pipeline):
    {"org_id": ..., "alias_id": ..., "zip_s3_key": "processed/{org}/{alias}/restore.zip", "actor": ...}

Legacy per-file payload (old pipeline — skip gracefully):
    {"org_id": ..., "alias_id": ..., "s3_key": "...", "actor": ...}

Usage (Docker CMD):
    python -m restore_engine.main
"""

import contextlib
import hashlib
import io
import json
import logging

import psycopg2
import redis
from minio import Minio
from prometheus_client import start_http_server

from shared.event_publisher import publish_study_status
from shared.logging import configure_logging
from shared.queue_names import RESTORE_JOBS, RESTORE_JOBS_PROCESSING
from shared.study_status import StudyStatus

from .audit_client import AuditClient
from .config import RestoreEngineSettings
from .ledger_client import LedgerClient
from .restore import restore_phi, restore_phi_zip

logger = logging.getLogger(__name__)


# ── Database helpers ──────────────────────────────────────────────────────────


def _update_to_restoring(conn, org_id: str, alias_id: str) -> bool:
    """Conditionally advance status to 'restoring' only if currently 'restoring'.

    Actually: this engine receives jobs that already have status='restoring'
    (set by the gateway when the restore upload is accepted). We just need to
    verify the status before proceeding.

    Returns True if the row exists and has status='restoring'.
    """
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT status FROM studies WHERE org_id = %s AND alias_id = %s::uuid",
                (org_id, alias_id),
            )
            row = cur.fetchone()
    return row is not None and row[0] == StudyStatus.restoring


def _get_sha256_original(conn, org_id: str, alias_id: str) -> str | None:
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT sha256_original FROM studies WHERE org_id = %s AND alias_id = %s::uuid",
                (org_id, alias_id),
            )
            row = cur.fetchone()
    return row[0] if row else None


def _update_restored(
    conn,
    org_id: str,
    alias_id: str,
    sha256_restored: str,
) -> None:
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE studies
                SET status = %s,
                    sha256_restored = %s,
                    updated_at = now()
                WHERE org_id = %s AND alias_id = %s::uuid AND status = %s
                """,
                (
                    StudyStatus.restored,
                    sha256_restored,
                    org_id,
                    alias_id,
                    StudyStatus.restoring,
                ),
            )
            if cur.rowcount != 1:
                raise RuntimeError(
                    f"_update_restored expected 1 updated row for alias_id={alias_id!r} "
                    f"(org={org_id!r}) but got {cur.rowcount} — "
                    "expected status='restoring', may have been modified concurrently"
                )


# ── Orphan recovery ───────────────────────────────────────────────────────────


def _recover_orphaned_jobs(redis_client, db_factory, org_id: str) -> None:
    processing = redis_client.lrange(RESTORE_JOBS_PROCESSING, 0, -1)
    if not processing:
        return

    logger.info("Orphan recovery: found %d entries in restore_jobs_processing", len(processing))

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
                redis_client.lpush(RESTORE_JOBS, raw_job)
                redis_client.lrem(RESTORE_JOBS_PROCESSING, 1, raw_job)
            elif row[0] == StudyStatus.restored:
                logger.info("Orphan: alias_id=%s already restored — removing from queue", alias_id)
                redis_client.lrem(RESTORE_JOBS_PROCESSING, 1, raw_job)
            else:
                logger.info("Orphan: alias_id=%s at status=%s — re-queuing", alias_id, row[0])
                redis_client.lpush(RESTORE_JOBS, raw_job)
                redis_client.lrem(RESTORE_JOBS_PROCESSING, 1, raw_job)

        except Exception:
            logger.exception("Orphan recovery failed for raw_job=%r", raw_job)


# ── Job processing ────────────────────────────────────────────────────────────


def _process_zip_restore(
    job: dict,
    raw_job: bytes,
    settings: RestoreEngineSettings,
    minio_client,
    redis_client,
    db_factory,
    ledger_client: LedgerClient,
    audit_client: AuditClient,
) -> None:
    """Process a ZIP-based restore job.

    Fetches the ZIP from MinIO, unpacks each .dcm entry, re-injects PHI,
    writes restored files to processed/{org_id}/{alias_id}/restored/{name},
    and advances status to 'restored' if at least one file succeeded.
    """
    org_id = job["org_id"]
    alias_id = job["alias_id"]
    zip_s3_key = job["zip_s3_key"]
    actor = job.get("actor", "unknown")

    logger.info("Processing ZIP restore_job: org=%s alias_id=%s zip_s3_key=%s", org_id, alias_id, zip_s3_key)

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
        logger.exception("Failed to look up study_instance_uid for alias_id=%s — will publish with None", alias_id)
        study_instance_uid_val = None

    # ── Verify status is 'restoring' ─────────────────────────────────────────
    with contextlib.closing(db_factory()) as conn:
        is_restoring = _update_to_restoring(conn, org_id, alias_id)

    if not is_restoring:
        logger.info("alias_id=%s is not in 'restoring' state — skipping stale job", alias_id)
        redis_client.lrem(RESTORE_JOBS_PROCESSING, 1, raw_job)
        return

    # ── Fetch sha256_original for logging ────────────────────────────────────
    with contextlib.closing(db_factory()) as conn:
        sha256_original = _get_sha256_original(conn, org_id, alias_id)

    # ── Fetch ZIP from MinIO ──────────────────────────────────────────────────
    response = minio_client.get_object("processed", zip_s3_key)
    try:
        zip_bytes = response.read()
    finally:
        response.close()
        response.release_conn()

    # ── Fetch original PHI from Secure Ledger ────────────────────────────────
    phi_tags = ledger_client.lookup(org_id=org_id, alias_id=alias_id)

    # ── Unpack ZIP and re-inject PHI into each file ───────────────────────────
    restored_files = restore_phi_zip(zip_bytes, phi_tags)

    if not restored_files:
        logger.warning(
            "ZIP restore for alias_id=%s produced 0 successfully restored files — "
            "status NOT advanced to 'restored'",
            alias_id,
        )
        redis_client.lrem(RESTORE_JOBS_PROCESSING, 1, raw_job)
        return

    # ── Write each restored file to MinIO ────────────────────────────────────
    for entry_name, restored_bytes in restored_files:
        dest_key = f"processed/{org_id}/{alias_id}/restored/{entry_name}"
        minio_client.put_object(
            "processed",
            dest_key,
            io.BytesIO(restored_bytes),
            length=len(restored_bytes),
            content_type="application/dicom",
        )
        logger.info("Written restored file to bucket=processed key=%s", dest_key)

    # ── Compute manifest hash over all restored files ─────────────────────────
    manifest_pairs = sorted(
        [(name, hashlib.sha256(data).hexdigest()) for name, data in restored_files],
        key=lambda t: t[0],
    )
    sha256_restored = hashlib.sha256(
        json.dumps(manifest_pairs, sort_keys=True).encode()
    ).hexdigest()

    logger.info(
        "Restore checksums: alias_id=%s sha256_original=%s sha256_restored=%s files=%d",
        alias_id,
        sha256_original,
        sha256_restored,
        len(restored_files),
    )

    # ── Advance status to 'restored' ─────────────────────────────────────────
    with contextlib.closing(db_factory()) as conn:
        _update_restored(conn, org_id, alias_id, sha256_restored)
    logger.info("Study alias_id=%s restored (%d files)", alias_id, len(restored_files))
    publish_study_status(
        redis_client,
        study_instance_uid=study_instance_uid_val,
        alias_id=alias_id,
        org_id=org_id,
        status=StudyStatus.restored,
    )

    # ── Record audit event ────────────────────────────────────────────────────
    audit_client.record(
        event_type="study_restored",
        org_id=org_id,
        alias_id=alias_id,
        actor=actor,
        outcome="success",
        metadata={"sha256_restored": sha256_restored, "files_restored": len(restored_files)},
    )

    # ── Remove from processing queue ─────────────────────────────────────────
    removed = redis_client.lrem(RESTORE_JOBS_PROCESSING, 1, raw_job)
    if removed == 0:
        logger.warning("LREM found 0 matches for restore_job — may have been double-removed")


def _process_job(
    raw_job: bytes,
    settings: RestoreEngineSettings,
    minio_client,
    redis_client,
    db_factory,
    ledger_client: LedgerClient,
    audit_client: AuditClient,
) -> None:
    job = json.loads(raw_job)
    org_id = job.get("org_id", "<unknown>")
    alias_id = job.get("alias_id", "<unknown>")

    # ── Dispatch: ZIP restore vs legacy per-file restore ─────────────────────
    if "zip_s3_key" in job:
        _process_zip_restore(
            job, raw_job, settings, minio_client, redis_client,
            db_factory, ledger_client, audit_client,
        )
    elif "s3_key" in job:
        # Legacy per-file jobs belong to the old pipeline — skip gracefully.
        logger.warning(
            "Legacy per-file restore job skipped (s3_key present, zip_s3_key absent): "
            "org=%s alias_id=%s",
            org_id,
            alias_id,
        )
        redis_client.lrem(RESTORE_JOBS_PROCESSING, 1, raw_job)
    else:
        logger.error(
            "Unrecognised restore job payload — neither zip_s3_key nor s3_key found: "
            "org=%s alias_id=%s",
            org_id,
            alias_id,
        )
        redis_client.lrem(RESTORE_JOBS_PROCESSING, 1, raw_job)


# ── Main loop ─────────────────────────────────────────────────────────────────


def run_loop(
    settings: RestoreEngineSettings,
    minio_client,
    redis_client,
    db_factory,
    ledger_client: LedgerClient,
    audit_client: AuditClient,
) -> None:
    _recover_orphaned_jobs(redis_client, db_factory, settings.org_id)
    logger.info("Restore Engine ready — waiting for jobs on restore_jobs")

    while True:
        raw_job = redis_client.blmove(
            RESTORE_JOBS,
            RESTORE_JOBS_PROCESSING,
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
                "Restore job failed — job remains in restore_jobs_processing. raw_job=%r",
                raw_job,
            )


def main() -> None:
    settings = RestoreEngineSettings()
    configure_logging(level=settings.log_level, service_name=settings.service_name)

    start_http_server(settings.metrics_port)
    logger.info("Prometheus metrics available on port %d", settings.metrics_port)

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

    ledger_client = LedgerClient(base_url=settings.secure_ledger_url)
    audit_client = AuditClient(base_url=settings.audit_log_url)

    try:
        run_loop(settings, minio_client, redis_client, db_factory, ledger_client, audit_client)
    finally:
        ledger_client.close()
        audit_client.close()


if __name__ == "__main__":
    main()
