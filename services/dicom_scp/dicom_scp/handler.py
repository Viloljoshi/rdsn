"""DICOM C-STORE event handler.

Extracted from main.py for testability — the handler receives injected dependencies
via closure so tests can pass mocks without touching environment variables.

Thread safety: pynetdicom spawns a new OS thread per C-STORE association, so
handle_store runs concurrently. Dependencies must be thread-safe:
  - minio.Minio: thread-safe (uses connection pooling internally)
  - redis.Redis: thread-safe when backed by a ConnectionPool
  - db_factory: callable that returns a new psycopg2 connection per call —
    psycopg2 connections are NOT thread-safe and must not be shared across threads.
"""

import contextlib
import io
import json
import logging
import re
import uuid
from collections.abc import Callable

from shared.study_status import StudyStatus

logger = logging.getLogger(__name__)

# DICOM UID character set: digits and dots only, 1–64 characters (PS3.5 sect. 9.1).
# Enforced here so adversarial UIDs (containing /, .., \x00, unicode) are rejected
# before reaching the MinIO key or the database TEXT column.
_DICOM_UID_RE = re.compile(r"^[0-9.]{1,64}$")

# DICOM C-STORE status codes
STATUS_SUCCESS = 0x0000
STATUS_OUT_OF_RESOURCES = 0xA700  # MinIO failure or oversized file
STATUS_CANNOT_UNDERSTAND = 0xC000  # Dataset decode failure


def make_store_handler(
    settings,
    minio_client,
    redis_client,
    db_factory: Callable,
):
    """Return an EVT_C_STORE handler with dependencies closed over.

    Args:
        settings: DicomScpSettings instance.
        minio_client: minio.Minio instance (thread-safe).
        redis_client: redis.Redis instance backed by a ConnectionPool (thread-safe).
        db_factory: Callable returning a new psycopg2 connection per invocation.
            Called once per C-STORE event — callers are responsible for the pool.

    Returns:
        Callable suitable for pynetdicom's evt.EVT_C_STORE handler registration.
    """

    def handle_store(event) -> int:
        """Process one C-STORE association event.

        Returns a DICOM status code:
          0x0000  Success
          0xA700  Out of Resources (MinIO failure, oversized file)
          0xC000  Cannot Understand (dataset decode failure)
        """
        # ── 1. Get raw DICOM bytes ────────────────────────────────────────────
        try:
            raw_bytes = event.encoded_dataset()
        except Exception as exc:
            logger.error("Failed to encode dataset from C-STORE event", exc_info=exc)
            return STATUS_CANNOT_UNDERSTAND

        # ── 2. File size guard ───────────────────────────────────────────────
        if len(raw_bytes) > settings.max_file_bytes:
            logger.warning(
                "DICOM file rejected: %d bytes exceeds limit of %d bytes (%d MB)",
                len(raw_bytes),
                settings.max_file_bytes,
                settings.dicom_max_file_mb,
            )
            return STATUS_OUT_OF_RESOURCES

        # ── 3. Extract and validate StudyInstanceUID ─────────────────────────
        try:
            raw_uid = str(event.dataset.StudyInstanceUID)
        except AttributeError:
            study_uid = str(uuid.uuid4())
            logger.warning(
                "StudyInstanceUID missing from C-STORE dataset; "
                "generated fallback UID: %s",
                study_uid,
            )
        else:
            if not _DICOM_UID_RE.match(raw_uid):
                # Adversarial or malformed UID — reject rather than propagate
                # invalid characters into the MinIO key or DB column.
                logger.warning(
                    "StudyInstanceUID contains invalid characters; "
                    "rejecting C-STORE. UID repr: %r",
                    raw_uid[:80],
                )
                return STATUS_CANNOT_UNDERSTAND
            study_uid = raw_uid

        # ── 4. Write raw bytes to MinIO originals/ ───────────────────────────
        # Key format: {org_id}/{study_uid}.dcm  (within the "originals" bucket)
        # Uses encoded_dataset() bytes — valid DICOM Part 10 file, no re-encode needed.
        s3_key = f"{settings.org_id}/{study_uid}.dcm"
        try:
            minio_client.put_object(
                "originals",
                s3_key,
                io.BytesIO(raw_bytes),
                length=len(raw_bytes),
                content_type="application/dicom",
            )
            logger.info("Stored DICOM file: originals/%s (%d bytes)", s3_key, len(raw_bytes))
        except Exception as exc:
            logger.error("MinIO write failed for originals/%s", s3_key, exc_info=exc)
            return STATUS_OUT_OF_RESOURCES

        # ── 5. Upsert studies row ────────────────────────────────────────────
        # Idempotent: duplicate C-STORE for the same study_uid updates updated_at only.
        # A new per-call connection is used — psycopg2 connections are not thread-safe.
        # contextlib.closing ensures conn.close() is called even if execute() raises.
        try:
            with contextlib.closing(db_factory()) as conn:
                with conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO studies (org_id, study_instance_uid, status)
                            VALUES (%s, %s, %s)
                            ON CONFLICT (org_id, study_instance_uid)
                            DO UPDATE SET updated_at = now()
                            """,
                            (settings.org_id, study_uid, StudyStatus.received),
                        )
            logger.info("Upserted studies row: org=%s study=%s", settings.org_id, study_uid)
        except Exception as exc:
            # File is safely written to MinIO — DB state can be reconciled by
            # re-running the upsert. Do not return an error to the PACS sender.
            logger.error(
                "DB upsert failed for study %s (file is in MinIO, will be reconciled)",
                study_uid,
                exc_info=exc,
            )

        # ── 6. Enqueue anonymisation job ─────────────────────────────────────
        # RPUSH appends to the right/tail of anon_jobs. The Anon Engine worker uses
        # BLMOVE(anon_jobs, anon_jobs_processing, LEFT, RIGHT) — pops from the left/head,
        # giving FIFO ordering. Do NOT switch to LPUSH without changing the consumer.
        job_payload = json.dumps({
            "org_id": settings.org_id,
            "study_uid": study_uid,
            "s3_key": s3_key,
        })
        try:
            redis_client.rpush("anon_jobs", job_payload)
            logger.info("Enqueued anon_job for study %s", study_uid)
        except Exception as exc:
            # File is in MinIO and DB row exists. A reconciliation pass can
            # re-queue studies whose status is "received" but have no pending job.
            logger.error(
                "Valkey enqueue failed for study %s (file is safe, needs re-queue)",
                study_uid,
                exc_info=exc,
            )

        return STATUS_SUCCESS

    return handle_store
