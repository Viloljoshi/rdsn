"""Anonymisation Engine entry point.

Standalone blocking worker — NOT a FastAPI/uvicorn app. The main loop calls
BLMOVE in a tight loop, picking one job at a time from the `anon_jobs` queue.

Atomic job pickup:
    BLMOVE("anon_jobs", "anon_jobs_processing", timeout=0, src="LEFT", dest="RIGHT")

The job stays in `anon_jobs_processing` until successful completion. On crash,
the orphan recovery pass on next startup re-queues or discards stale entries.

Usage (Docker CMD):
    python -m anon_engine.main

Usage (local dev):
    uv run python -m anon_engine.main
"""

import contextlib
import hashlib
import io
import json
import logging
import uuid

import psycopg2
import redis
from minio import Minio
from prometheus_client import start_http_server
from pydicom.uid import generate_uid

from shared.logging import configure_logging
from shared.study_status import StudyStatus

from .anonymise import anonymise
from .config import AnonEngineSettings
from .ledger_client import LedgerClient

logger = logging.getLogger(__name__)


# ── Database helpers ──────────────────────────────────────────────────────────


def _update_status(conn, org_id: str, study_uid: str, new_status: str, from_status: str) -> bool:
    """Conditionally advance the study status.

    Returns True if the row was updated (expected predecessor), False if the
    row was already in a later state (skip or already processed).
    """
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE studies
                SET status = %s, updated_at = now()
                WHERE org_id = %s AND study_instance_uid = %s AND status = %s
                """,
                (new_status, org_id, study_uid, from_status),
            )
            return cur.rowcount == 1


def _update_anonymised(
    conn,
    org_id: str,
    study_uid: str,
    alias_id: str,
    sha256_original: str,
    sha256_anonymised: str,
) -> None:
    """Set status=anonymised and record alias_id + SHA-256 checksums.

    Raises RuntimeError if the UPDATE matched 0 rows — indicates a concurrent
    state change moved the study out of 'anonymising' unexpectedly. Leaving the
    job in anon_jobs_processing ensures operator visibility rather than a
    silent no-op that loses the alias/checksum data.
    """
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE studies
                SET status = %s,
                    alias_id = %s::uuid,
                    sha256_original = %s,
                    sha256_anonymised = %s,
                    updated_at = now()
                WHERE org_id = %s AND study_instance_uid = %s AND status = %s
                """,
                (
                    StudyStatus.anonymised,
                    alias_id,
                    sha256_original,
                    sha256_anonymised,
                    org_id,
                    study_uid,
                    StudyStatus.anonymising,
                ),
            )
            if cur.rowcount != 1:
                raise RuntimeError(
                    f"_update_anonymised expected 1 updated row for study {study_uid!r} "
                    f"(org={org_id!r}) but got {cur.rowcount} — expected status='anonymising', "
                    "may have been modified concurrently"
                )


# ── Orphan recovery ───────────────────────────────────────────────────────────


def _recover_orphaned_jobs(redis_client, db_factory, org_id: str) -> None:
    """On startup, recover jobs left in anon_jobs_processing from a prior crash.

    For each entry in anon_jobs_processing:
    - If studies.status is 'anonymised' or later: job completed but LREM
      did not fire — remove from processing queue.
    - If studies.status is 'anonymising' or 'received': job was interrupted —
      push back to the head of anon_jobs for reprocessing.
    """
    processing = redis_client.lrange("anon_jobs_processing", 0, -1)
    if not processing:
        return

    logger.info("Orphan recovery: found %d entries in anon_jobs_processing", len(processing))

    for raw_job in processing:
        try:
            job = json.loads(raw_job)
            study_uid = job.get("study_uid", "")

            with contextlib.closing(db_factory()) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT status FROM studies WHERE org_id = %s AND study_instance_uid = %s",
                        (org_id, study_uid),
                    )
                    row = cur.fetchone()

            if row is None:
                # No DB row — cannot determine state; re-queue defensively
                logger.warning("Orphan: no DB row for study %s — re-queuing", study_uid)
                redis_client.lpush("anon_jobs", raw_job)
                redis_client.lrem("anon_jobs_processing", 1, raw_job)
            elif row[0] in (StudyStatus.anonymised, StudyStatus.delivered,
                            StudyStatus.restoring, StudyStatus.restored):
                # Already completed — just clean up the processing queue entry
                logger.info("Orphan: study %s already at status=%s — removing from queue", study_uid, row[0])
                redis_client.lrem("anon_jobs_processing", 1, raw_job)
            else:
                # Interrupted mid-process — push back for reprocessing
                logger.info("Orphan: study %s at status=%s — re-queuing", study_uid, row[0])
                redis_client.lpush("anon_jobs", raw_job)
                redis_client.lrem("anon_jobs_processing", 1, raw_job)

        except Exception:
            logger.exception("Orphan recovery failed for raw_job=%r — leaving in queue", raw_job)


# ── Job processing ────────────────────────────────────────────────────────────


def _process_job(
    raw_job: bytes,
    settings: AnonEngineSettings,
    minio_client,
    redis_client,
    db_factory,
    ledger_client: LedgerClient,
) -> None:
    """Process one anonymisation job end-to-end.

    The job stays in anon_jobs_processing for the full duration. On success,
    LREM removes it. On failure, an exception is raised and the job remains in
    the processing queue for operator inspection / orphan recovery on restart.

    The raw_job bytes are used verbatim for LREM — never re-serialise the
    parsed dict, as key ordering changes would cause LREM to find 0 matches.
    """
    job = json.loads(raw_job)
    org_id = job["org_id"]
    study_uid = job["study_uid"]
    s3_key = job["s3_key"]

    logger.info("Processing anon_job: org=%s study=%s", org_id, study_uid)

    # ── Mark as anonymising (conditional — only from 'received') ─────────────
    with contextlib.closing(db_factory()) as conn:
        updated = _update_status(conn, org_id, study_uid, StudyStatus.anonymising, StudyStatus.received)

    if not updated:
        # Study is already in a later state — job is a duplicate or stale entry.
        # Remove from processing queue without re-processing.
        logger.info("Study %s already past 'received' — skipping (stale job)", study_uid)
        redis_client.lrem("anon_jobs_processing", 1, raw_job)
        return

    # ── Fetch raw DICOM from MinIO ────────────────────────────────────────────
    response = minio_client.get_object("originals", s3_key)
    try:
        raw_bytes = response.read()
    finally:
        response.close()
        response.release_conn()

    sha256_original = hashlib.sha256(raw_bytes).hexdigest()

    # ── Generate aliases ──────────────────────────────────────────────────────
    alias_id = str(uuid.uuid4())
    alias_study_uid = generate_uid()

    # ── Anonymise ─────────────────────────────────────────────────────────────
    anon_bytes, phi_dict = anonymise(raw_bytes, alias_patient_id=alias_id, alias_study_uid=alias_study_uid)
    sha256_anonymised = hashlib.sha256(anon_bytes).hexdigest()

    # ── Write anonymised file to MinIO ────────────────────────────────────────
    anon_s3_key = f"{org_id}/{alias_id}.dcm"
    minio_client.put_object(
        "anonymised",
        anon_s3_key,
        io.BytesIO(anon_bytes),
        length=len(anon_bytes),
        content_type="application/dicom",
    )
    logger.info("Written anonymised file: anonymised/%s", anon_s3_key)

    # ── Store encrypted PHI in Secure Ledger ─────────────────────────────────
    # Failure here leaves status as 'anonymising' (file is in MinIO, ledger missing).
    # Operator must re-run the ledger store manually or via reconciliation.
    ledger_client.store(alias_id=alias_id, org_id=org_id, phi_payload=phi_dict)
    logger.info("Stored PHI in Secure Ledger: alias_id=%s", alias_id)

    # ── Advance status to anonymised ─────────────────────────────────────────
    # Only after BOTH MinIO write AND Ledger write succeed.
    with contextlib.closing(db_factory()) as conn:
        _update_anonymised(conn, org_id, study_uid, alias_id, sha256_original, sha256_anonymised)
    logger.info("Study %s anonymised → alias_id=%s", study_uid, alias_id)

    # ── Remove from processing queue ─────────────────────────────────────────
    # Use the original raw_job bytes — never re-serialise (JSON key order may differ).
    removed = redis_client.lrem("anon_jobs_processing", 1, raw_job)
    if removed == 0:
        logger.warning("LREM found 0 matches for job — job may have been double-removed")


# ── Main loop ─────────────────────────────────────────────────────────────────


def run_loop(
    settings: AnonEngineSettings,
    minio_client,
    redis_client,
    db_factory,
    ledger_client: LedgerClient,
) -> None:
    """Blocking job loop. Runs until the process receives SIGTERM/SIGINT."""
    _recover_orphaned_jobs(redis_client, db_factory, settings.org_id)

    logger.info("Anon Engine ready — waiting for jobs on anon_jobs")

    while True:
        # BLMOVE: atomic move from anon_jobs (head/LEFT) → anon_jobs_processing (tail/RIGHT).
        # Returns None only on timeout; with timeout=0 it blocks forever.
        raw_job = redis_client.blmove(
            "anon_jobs",
            "anon_jobs_processing",
            timeout=settings.blmove_timeout,
            src="LEFT",
            dest="RIGHT",
        )
        if raw_job is None:
            continue

        try:
            _process_job(raw_job, settings, minio_client, redis_client, db_factory, ledger_client)
        except Exception:
            logger.exception(
                "Job processing failed — job remains in anon_jobs_processing for operator review. "
                "raw_job=%r",
                raw_job,
            )


def main() -> None:
    settings = AnonEngineSettings()
    configure_logging(level=settings.log_level, service_name=settings.service_name)

    # Prometheus metrics HTTP server — runs in a daemon thread so it doesn't
    # block the main loop and exits automatically when the process dies.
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

    try:
        run_loop(settings, minio_client, redis_client, db_factory, ledger_client)
    finally:
        ledger_client.close()


if __name__ == "__main__":
    main()
