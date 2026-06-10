"""DICOM C-STORE event handler and association lifecycle handlers.

Extracted from main.py for testability — handlers receive injected dependencies
via closure so tests can pass mocks without touching environment variables.

Thread safety: pynetdicom spawns a new OS thread per C-STORE association, so
handle_store runs concurrently. Dependencies must be thread-safe:
  - minio.Minio: thread-safe (uses connection pooling internally)
  - redis.Redis: thread-safe when backed by a ConnectionPool
  - db_factory: callable that returns a new psycopg2 connection per call —
    psycopg2 connections are NOT thread-safe and must not be shared across threads.
  - _assoc_registry / _registry_lock: protected by the caller-supplied lock.
"""

import contextlib
import io
import json
import logging
import re
import threading
import uuid
from collections.abc import Callable

from shared.event_publisher import publish_study_status
from shared.queue_names import ANON_JOBS, RESULT_INGEST_JOBS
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

# AI result SOP class UIDs (PS3.6 — preserved in result files per R10)
_AI_RESULT_SOP_EXACT = frozenset({
    "1.2.840.10008.5.1.4.1.1.11.1",  # Grayscale Softcopy Presentation State (GSPS)
    "1.2.840.10008.5.1.4.1.1.66.4",  # Segmentation Storage (SEG)
})
_AI_RESULT_SR_PREFIX = "1.2.840.10008.5.1.4.1.1.88."  # All SR variants


def _is_ai_result_sop(sop_class_uid: str) -> bool:
    return sop_class_uid in _AI_RESULT_SOP_EXACT or sop_class_uid.startswith(_AI_RESULT_SR_PREFIX)


def _handle_result_store(event, raw_bytes, study_uid, sop_class_uid, sop_uid,
                          db_factory, minio_client, redis_client, settings, logger):
    """Handle an inbound AI result SOP (SR/GSPS/SEG).

    Always returns STATUS_SUCCESS — we must not fail the vendor's C-STORE
    even if we cannot match or store the result.
    """
    sending_ae = getattr(event.assoc.requestor, 'ae_title', '').strip()

    # 1. Lookup study by study_instance_uid OR alias_study_uid.
    # AI vendors return SRs carrying the anonymised alias UID (alias_study_uid),
    # not the original UID — so we must check both columns.
    conn = db_factory()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, alias_id, org_id, source_ae_title, source_host, source_port, edge_id
                    FROM studies
                    WHERE study_instance_uid = %s OR alias_study_uid = %s
                    LIMIT 1
                    """,
                    (study_uid, study_uid),
                )
                row = cur.fetchone()
    finally:
        conn.close()

    if row is None:
        logger.warning(
            "result_unmatched: no study found for study_uid=%s sop_class=%s sending_ae=%s",
            study_uid, sop_class_uid, sending_ae,
        )
        # Accept C-STORE but don't store (R9)
        return STATUS_SUCCESS

    study_id, alias_id, org_id, source_ae_title, source_host, source_port, edge_id = row
    alias_id_str = str(alias_id)

    # 2. Check if sending AE is a known vendor (soft check — proceed regardless)
    conn2 = db_factory()
    try:
        with conn2:
            with conn2.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM ai_destinations WHERE org_id = %s AND ae_title = %s LIMIT 1",
                    (org_id, sending_ae),
                )
                known_vendor = cur.fetchone() is not None
    finally:
        conn2.close()

    if not known_vendor and sending_ae:
        logger.warning(
            "unknown_vendor: AE title %r not in ai_destinations for org=%s",
            sending_ae, org_id,
        )

    # 3. Store raw bytes to MinIO (preserve private tags — no anonymisation, R10)
    minio_key = f"{org_id}/{alias_id_str}/results/{sop_uid}.dcm"
    try:
        minio_client.put_object(
            "anonymised",
            minio_key,
            io.BytesIO(raw_bytes),
            length=len(raw_bytes),
            content_type="application/dicom",
        )
    except Exception as exc:
        logger.error("Failed to store result SOP to MinIO: %s", exc, exc_info=exc)
        return STATUS_SUCCESS  # Accept anyway — don't fail vendor's C-STORE

    # 4. Edge-origin studies have NO central PHI vault entry — central must NOT
    #    re-identify them (the ledger lookup would 404 and the result would be lost).
    #    Hold the de-identified result at ai_result_available for the edge to poll,
    #    and do NOT enqueue RESULT_INGEST_JOBS.
    if edge_id is not None:
        conn3 = db_factory()
        try:
            with conn3:
                with conn3.cursor() as cur:
                    cur.execute(
                        "UPDATE studies SET status = %s WHERE id = %s",
                        ("ai_result_available", study_id),
                    )
        except Exception as exc:
            logger.error("Failed to set ai_result_available for edge result: %s", exc, exc_info=exc)
        finally:
            conn3.close()
        logger.info(
            "edge result held for poll: alias_id=%s sop_class=%s minio_key=%s (no central re-id)",
            alias_id_str, sop_class_uid, minio_key,
        )
        return STATUS_SUCCESS

    # 4b. Central-origin study: update status to ai_result_received
    conn3 = db_factory()
    try:
        with conn3:
            with conn3.cursor() as cur:
                cur.execute(
                    "UPDATE studies SET status = %s WHERE id = %s",
                    ("ai_result_received", study_id),
                )
    except Exception as exc:
        logger.error("Failed to update study status for result: %s", exc, exc_info=exc)
    finally:
        conn3.close()

    # 5. Enqueue result ingest job (central re-identification path)
    job = {
        "study_id": study_id,
        "alias_id": alias_id_str,
        "org_id": str(org_id),
        "sop_uid": sop_uid,
        "sop_class_uid": sop_class_uid,
        "minio_key": minio_key,
        "source_ae_title": source_ae_title,
        "source_host": source_host,
        "source_port": source_port,
    }
    try:
        redis_client.lpush(RESULT_INGEST_JOBS, json.dumps(job))
    except Exception as exc:
        logger.error("Failed to enqueue result ingest job: %s", exc, exc_info=exc)

    logger.info(
        "ai_result_received: alias_id=%s sop_class=%s minio_key=%s",
        alias_id_str, sop_class_uid, minio_key,
    )
    return STATUS_SUCCESS


def make_store_handler(
    settings,
    minio_client,
    redis_client,
    db_factory: Callable,
    assoc_registry: dict,
    registry_lock: threading.Lock,
):
    """Return an EVT_C_STORE handler with dependencies closed over.

    Args:
        settings: DicomScpSettings instance.
        minio_client: minio.Minio instance (thread-safe).
        redis_client: redis.Redis instance backed by a ConnectionPool (thread-safe).
        db_factory: Callable returning a new psycopg2 connection per invocation.
            Called once per C-STORE event — callers are responsible for the pool.
        assoc_registry: Shared dict mapping id(assoc) → set[study_uid]. Protected
            by registry_lock. The EVT_RELEASED/EVT_ABORTED handlers pop from it.
        registry_lock: threading.Lock guarding assoc_registry.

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

        # ── 4. Extract SOPInstanceUID for per-file MinIO key ─────────────────
        try:
            raw_sop = str(event.dataset.SOPInstanceUID)
        except AttributeError:
            sop_instance_uid = str(uuid.uuid4())
            logger.warning(
                "SOPInstanceUID missing from C-STORE dataset; "
                "generated fallback UID: %s",
                sop_instance_uid,
            )
        else:
            if _DICOM_UID_RE.match(raw_sop):
                sop_instance_uid = raw_sop
            else:
                # Invalid SOP UID — use a UUID fallback so the file is still stored
                sop_instance_uid = str(uuid.uuid4())
                logger.warning(
                    "SOPInstanceUID contains invalid characters; using fallback UUID. "
                    "UID repr: %r",
                    raw_sop[:80],
                )

        # ── 4b. Extract SOPClassUID for result detection ─────────────────────
        try:
            sop_class_uid = str(event.dataset.SOPClassUID)
        except AttributeError:
            sop_class_uid = ""

        # ── 4c. Branch into result ingest path for AI result SOPs ────────────
        if _is_ai_result_sop(sop_class_uid):
            return _handle_result_store(
                event, raw_bytes, study_uid, sop_class_uid, sop_instance_uid,
                db_factory, minio_client, redis_client, settings, logger,
            )

        # ── 5. Write raw bytes to MinIO originals/ ───────────────────────────
        # Key format: originals/{org_id}/{study_uid}/{sop_instance_uid}.dcm
        s3_key = f"{settings.org_id}/{study_uid}/{sop_instance_uid}.dcm"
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

        # ── 6. Extract source PACS connection info from the association ─────────
        # requestor.ae_title is bytes in pynetdicom — decode and strip whitespace.
        # Any attribute access may fail (e.g. in tests or unusual association types),
        # so we fall back to None for all three fields if anything goes wrong.
        try:
            requestor = event.assoc.requestor
            source_ae_title = requestor.ae_title
            if isinstance(source_ae_title, bytes):
                source_ae_title = source_ae_title.decode("ascii", errors="replace").strip()
            else:
                source_ae_title = str(source_ae_title).strip() if source_ae_title else None
            source_host = requestor.address or None
            source_port = int(requestor.port) if requestor.port else None
        except Exception:
            source_ae_title = None
            source_host = None
            source_port = None

        # ── 6b. Extract DICOM routing tags for rule evaluation ───────────────
        # Tags are stored on first file only (first-file-wins via DO NOTHING on conflict).
        # Values are truncated to 200 chars to guard against pathological inputs.
        def _get_tag(keyword: str) -> str | None:
            try:
                val = str(getattr(event.dataset, keyword, None) or "").strip()
                return val[:200] if val else None
            except Exception:
                return None

        dicom_modality = _get_tag("Modality")
        dicom_body_part = _get_tag("BodyPartExamined")
        dicom_study_desc = _get_tag("StudyDescription")
        dicom_referring_physician = _get_tag("ReferringPhysicianName")
        dicom_institution = _get_tag("InstitutionName")

        # ── 7. Atomic upsert — increment files_received ──────────────────────
        # INSERT on first file; ON CONFLICT increments counter and timestamp.
        # Never a read-modify-write — the increment expression is evaluated by
        # PostgreSQL under row-level lock, so concurrent handlers are safe.
        # Source PACS and routing tag columns are set on INSERT only — not
        # overwritten on conflict, so the first file's values are authoritative.
        try:
            with contextlib.closing(db_factory()) as conn:
                with conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO studies
                                (org_id, study_instance_uid, status,
                                 files_received, last_file_received_at,
                                 source_ae_title, source_host, source_port,
                                 modality, body_part_examined, study_description,
                                 referring_physician, institution_name)
                            VALUES (%s, %s, %s, 1, now(), %s, %s, %s,
                                    %s, %s, %s, %s, %s)
                            ON CONFLICT (org_id, study_instance_uid)
                            DO UPDATE SET
                                files_received = studies.files_received + 1,
                                last_file_received_at = now()
                            RETURNING files_received
                            """,
                            (
                                settings.org_id, study_uid, StudyStatus.receiving,
                                source_ae_title, source_host, source_port,
                                dicom_modality, dicom_body_part, dicom_study_desc,
                                dicom_referring_physician, dicom_institution,
                            ),
                        )
                        upsert_row = cur.fetchone()
                        is_first_file = upsert_row is not None and upsert_row[0] == 1
            logger.info(
                "Upserted studies row (receiving): org=%s study=%s",
                settings.org_id, study_uid,
            )
            if is_first_file:
                publish_study_status(
                    study_instance_uid=study_uid,
                    alias_id=None,
                    org_id=settings.org_id,
                    status=StudyStatus.receiving,
                )
        except Exception as exc:
            # File is safely written to MinIO — DB state can be reconciled later.
            # Do not return an error to the PACS sender; do not register in the
            # association registry (we cannot be sure the row exists).
            logger.error(
                "DB upsert failed for study %s (file is in MinIO, will be reconciled)",
                study_uid,
                exc_info=exc,
            )
            # Still return success to PACS — file is safe in object storage.
            return STATUS_SUCCESS

        # ── 8. Register study in per-association registry ─────────────────────
        # EVT_RELEASED/EVT_ABORTED handlers read this to know which studies to
        # enqueue. id(event.assoc) is stable for the full association lifetime.
        assoc_id = id(event.assoc)
        with registry_lock:
            assoc_registry[assoc_id].add(study_uid)

        return STATUS_SUCCESS

    return handle_store


def _enqueue_studies(study_uids, redis_client, db_factory: Callable, org_id: str, audit_client=None) -> None:
    """Attempt to transition each study from 'receiving' → 'received' and enqueue.

    Uses a conditional UPDATE (WHERE status='receiving') as the at-most-once guard.
    If rowcount == 0, the study was already enqueued by another path — skip silently.

    Args:
        study_uids: Iterable of study_instance_uid strings.
        redis_client: Thread-safe redis.Redis instance.
        db_factory: Callable returning a fresh psycopg2 connection.
        org_id: Organisation ID for the studies.
        audit_client: Optional AuditClient — records study.received events when provided.
    """
    for study_uid in study_uids:
        try:
            with contextlib.closing(db_factory()) as conn:
                with conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            UPDATE studies
                            SET status = %s, updated_at = now()
                            WHERE org_id = %s
                              AND study_instance_uid = %s
                              AND status = %s
                            """,
                            (StudyStatus.received, org_id, study_uid, StudyStatus.receiving),
                        )
                        updated = cur.rowcount == 1

            if not updated:
                logger.info(
                    "Study %s already past 'receiving' — skipping enqueue (at-most-once guard)",
                    study_uid,
                )
                continue

            publish_study_status(
                study_instance_uid=study_uid,
                alias_id=None,
                org_id=org_id,
                status=StudyStatus.received,
            )
            job_payload = json.dumps({"org_id": org_id, "study_uid": study_uid})
            redis_client.rpush(ANON_JOBS, job_payload)
            logger.info("Enqueued anon_job for study %s", study_uid)

            if audit_client is not None:
                source_ae = None
                try:
                    with contextlib.closing(db_factory()) as conn:
                        with conn.cursor() as cur:
                            cur.execute(
                                "SELECT source_ae_title FROM studies WHERE org_id = %s AND study_instance_uid = %s",
                                (org_id, study_uid),
                            )
                            row = cur.fetchone()
                    if row:
                        source_ae = row[0]
                except Exception:
                    pass
                audit_client.record(
                    event_type="study.received",
                    org_id=org_id,
                    alias_id=None,
                    actor=source_ae,
                    outcome="success",
                    study_instance_uid=study_uid,
                )

        except Exception:
            logger.exception(
                "Failed to enqueue study %s (org=%s) — will be retried by timer fallback",
                study_uid, org_id,
            )


def make_released_handler(
    settings,
    assoc_registry: dict,
    registry_lock: threading.Lock,
    redis_client,
    db_factory: Callable,
    audit_client=None,
):
    """Return an EVT_RELEASED handler that enqueues studies received in this association.

    Args:
        settings: DicomScpSettings instance.
        assoc_registry: Shared dict mapping id(assoc) → set[study_uid].
        registry_lock: threading.Lock guarding assoc_registry.
        redis_client: Thread-safe redis.Redis instance.
        db_factory: Callable returning a fresh psycopg2 connection.

    Returns:
        Callable suitable for pynetdicom's evt.EVT_RELEASED handler registration.
    """

    def handle_released(event) -> None:
        assoc_id = id(event.assoc)
        with registry_lock:
            study_uids = assoc_registry.pop(assoc_id, set())

        if not study_uids:
            logger.debug("EVT_RELEASED: no studies registered for assoc %d — nothing to enqueue", assoc_id)
            return

        logger.info(
            "EVT_RELEASED: enqueueing %d study(s) for assoc %d: %s",
            len(study_uids), assoc_id, study_uids,
        )
        _enqueue_studies(study_uids, redis_client, db_factory, settings.org_id, audit_client)

    return handle_released


def make_aborted_handler(
    settings,
    assoc_registry: dict,
    registry_lock: threading.Lock,
    redis_client,
    db_factory: Callable,
    audit_client=None,
):
    """Return an EVT_ABORTED handler that enqueues studies if enough files were received.

    Only enqueues if files_received >= settings.min_files_for_enqueue_on_abort.
    This avoids queuing jobs for association probes that abort immediately.

    Args:
        settings: DicomScpSettings instance.
        assoc_registry: Shared dict mapping id(assoc) → set[study_uid].
        registry_lock: threading.Lock guarding assoc_registry.
        redis_client: Thread-safe redis.Redis instance.
        db_factory: Callable returning a fresh psycopg2 connection.

    Returns:
        Callable suitable for pynetdicom's evt.EVT_ABORTED handler registration.
    """

    def handle_aborted(event) -> None:
        assoc_id = id(event.assoc)
        with registry_lock:
            study_uids = assoc_registry.pop(assoc_id, set())

        if not study_uids:
            logger.debug("EVT_ABORTED: no studies registered for assoc %d — nothing to enqueue", assoc_id)
            return

        # Filter: only enqueue studies that have received the minimum file count.
        # files_received is read from DB; compare against config threshold.
        min_files = settings.min_files_for_enqueue_on_abort
        eligible = set()
        for study_uid in study_uids:
            try:
                with contextlib.closing(db_factory()) as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT files_received FROM studies "
                            "WHERE org_id = %s AND study_instance_uid = %s",
                            (settings.org_id, study_uid),
                        )
                        row = cur.fetchone()
                if row is not None and row[0] >= min_files:
                    eligible.add(study_uid)
                else:
                    logger.info(
                        "EVT_ABORTED: study %s has %s file(s) — below threshold %d, skipping",
                        study_uid, row[0] if row else "0", min_files,
                    )
            except Exception:
                logger.exception(
                    "EVT_ABORTED: failed to check files_received for study %s — skipping",
                    study_uid,
                )

        if not eligible:
            logger.debug("EVT_ABORTED: no eligible studies for assoc %d", assoc_id)
            return

        logger.info(
            "EVT_ABORTED: enqueueing %d eligible study(s) for assoc %d: %s",
            len(eligible), assoc_id, eligible,
        )
        _enqueue_studies(eligible, redis_client, db_factory, settings.org_id, audit_client)

    return handle_aborted
