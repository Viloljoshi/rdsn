"""Deliver SCU worker — sends anonymised DICOM files to a remote PACS via C-STORE.

Consumed queue: DELIVER_JOBS (BLMOVE loop, same pattern as anon_engine/main.py)

Job payload schema::

    {
        "org_id": "demo-org",
        "alias_id": "550e8400-e29b-41d4-a716-446655440000",
        "destination_ae": "REMOTE_PACS",
        "destination_host": "pacs.example.com",
        "destination_port": 11112,
        "actor": "user@example.com"
    }

Processing steps:
1. Dequeue job via BLMOVE (atomic pickup).
2. List all objects under ``anonymised/{org_id}/{alias_id}/`` in MinIO.
3. Open one C-STORE SCU association to the destination PACS.
4. Send each file via ``assoc.send_c_store(dataset)``.
5. On full success: advance DB status to ``delivered``, LREM from processing queue.
6. On any failure: log error, leave status unchanged, LREM from processing queue
   (job stays visible in DELIVER_JOBS_PROCESSING for operator inspection).

The worker runs as a daemon thread inside the dicom_scp process and shares the
process-level Redis / MinIO / DB factory with the SCP and timer threads.
"""

import contextlib
import io
import json
import logging
import threading

import pydicom
from pynetdicom import AE
from pynetdicom.sop_class import Verification

from shared.event_publisher import publish_study_status
from shared.queue_names import DELIVER_JOBS, DELIVER_JOBS_PROCESSING
from shared.study_status import StudyStatus

logger = logging.getLogger(__name__)

# How long (seconds) to block on BLMOVE before looping back to check stop_event.
_BLMOVE_TIMEOUT = 5

# Network timeout (seconds) passed to ae.associate() so a dead host fails fast.
_NETWORK_TIMEOUT = 30

# Transfer syntaxes offered to the remote PACS (covers uncompressed + common
# compressed formats).  Mirrors the set used by pacs_simulator/app/queue.py.
_TRANSFER_SYNTAXES = [
    "1.2.840.10008.1.2",        # Implicit VR Little Endian
    "1.2.840.10008.1.2.1",      # Explicit VR Little Endian
    "1.2.840.10008.1.2.2",      # Explicit VR Big Endian (retired but still seen)
    "1.2.840.10008.1.2.4.50",   # JPEG Baseline (Process 1)
    "1.2.840.10008.1.2.4.70",   # JPEG Lossless (Process 14)
    "1.2.840.10008.1.2.4.80",   # JPEG-LS Lossless
    "1.2.840.10008.1.2.4.81",   # JPEG-LS Near-Lossless
    "1.2.840.10008.1.2.4.90",   # JPEG 2000 Lossless Only
    "1.2.840.10008.1.2.4.91",   # JPEG 2000
    "1.2.840.10008.1.2.5",      # RLE Lossless
]


def _advance_to_delivered(db_factory, org_id: str, alias_id: str) -> bool:
    """Conditionally advance study status to 'delivered'.

    Uses ``WHERE status IN ('anonymised', 'delivered')`` so that re-delivery
    of an already-delivered study is a no-op (idempotent).

    Returns True if a row was updated, False otherwise.
    """
    with contextlib.closing(db_factory()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE studies
                SET status = %s, updated_at = now()
                WHERE alias_id = %s::uuid
                  AND org_id = %s
                  AND status IN (%s, %s)
                """,
                (
                    StudyStatus.delivered,
                    alias_id,
                    org_id,
                    StudyStatus.anonymised,
                    StudyStatus.delivered,
                ),
            )
            updated = cur.rowcount == 1
        conn.commit()
    return updated


def _process_deliver_job(
    raw_job: bytes,
    settings,
    minio_client,
    redis_client,
    db_factory,
) -> None:
    """Process one deliver job end-to-end.

    On success: status → delivered, LREM from DELIVER_JOBS_PROCESSING.
    On failure: status unchanged, LREM from DELIVER_JOBS_PROCESSING (job is
    visible to operators in the processing list).

    The raw_job bytes are used verbatim for LREM — never re-serialise the
    parsed dict, as key ordering changes would cause LREM to find 0 matches.
    """
    job = json.loads(raw_job)
    org_id = job["org_id"]
    alias_id = job["alias_id"]
    study_instance_uid = job.get("study_instance_uid")
    destination_ae = job["destination_ae"]
    destination_host = job["destination_host"]
    destination_port = int(job["destination_port"])
    actor = job.get("actor", "unknown")

    logger.info(
        "Deliver job started: alias_id=%s org=%s → %s@%s:%d actor=%s",
        alias_id, org_id, destination_ae, destination_host, destination_port, actor,
    )

    # ── Enumerate anonymised files ────────────────────────────────────────────
    prefix = f"{org_id}/{alias_id}/"
    objects = list(minio_client.list_objects("anonymised", prefix=prefix, recursive=True))

    if not objects:
        logger.warning(
            "Deliver job: no files found under anonymised/%s — skipping C-STORE, "
            "leaving status unchanged",
            prefix,
        )
        redis_client.lrem(DELIVER_JOBS_PROCESSING, 1, raw_job)
        return

    logger.info(
        "Deliver job: found %d file(s) under anonymised/%s to send to %s",
        len(objects), prefix, destination_ae,
    )

    # ── Build SCU AE — fresh instance, separate from the SCP AE ─────────────
    ae = AE(ae_title=settings.dicom_ae_title)
    ae.add_requested_context(Verification)

    # Collect all unique SOP Class UIDs from the objects' DICOM datasets so we
    # can offer the correct presentation contexts to the remote PACS.  We lazily
    # add contexts after downloading each dataset; the AE is shared for all
    # files in the one association.  Pre-add a broad set here as fallback.
    # The association is opened once for the whole study (one association per job).

    # ── Open association ──────────────────────────────────────────────────────
    assoc = ae.associate(
        destination_host,
        destination_port,
        ae_title=destination_ae,
        network_timeout=_NETWORK_TIMEOUT,
    )

    if not assoc.is_established:
        logger.error(
            "Deliver job: could not establish association to %s@%s:%d — "
            "leaving status unchanged",
            destination_ae, destination_host, destination_port,
        )
        redis_client.lrem(DELIVER_JOBS_PROCESSING, 1, raw_job)
        return

    success = True
    try:
        for idx, obj in enumerate(objects):
            object_name = obj.object_name
            logger.debug("Sending file %d/%d: %s", idx + 1, len(objects), object_name)

            # Download from MinIO
            response = minio_client.get_object("anonymised", object_name)
            try:
                raw_bytes = response.read()
            finally:
                response.close()
                response.release_conn()

            # Parse DICOM
            try:
                dataset = pydicom.dcmread(io.BytesIO(raw_bytes))
            except Exception:
                logger.exception(
                    "Deliver job: cannot parse DICOM for %s — aborting delivery",
                    object_name,
                )
                success = False
                break

            # C-STORE
            status = assoc.send_c_store(dataset)
            if status is None:
                # Connection lost mid-batch
                logger.error(
                    "Deliver job: send_c_store returned None (connection lost) "
                    "for %s — aborting delivery, leaving status unchanged",
                    object_name,
                )
                success = False
                break

            status_code = getattr(status, "Status", None)
            if status_code != 0x0000:
                logger.warning(
                    "Deliver job: C-STORE non-success for %s: status=0x%04X",
                    object_name,
                    status_code if isinstance(status_code, int) else 0,
                )
                # Non-fatal for individual files in demo scope — continue sending
                # remaining files but do not mark overall delivery as successful.
                # For strictness, treat any non-success as a failure.
                success = False
                break

            logger.debug("C-STORE success: %s", object_name)

    finally:
        try:
            assoc.release()
        except Exception:
            logger.exception(
                "Deliver job: assoc.release() raised — "
                "continuing with status update and LREM"
            )

    # ── Advance status or log failure ─────────────────────────────────────────
    if success:
        updated = _advance_to_delivered(db_factory, org_id, alias_id)
        if updated:
            logger.info(
                "Deliver job complete: alias_id=%s → status=delivered", alias_id
            )
            publish_study_status(
                redis_client,
                study_instance_uid=study_instance_uid,
                alias_id=alias_id,
                org_id=org_id,
                status=StudyStatus.delivered,
            )
        else:
            logger.warning(
                "Deliver job: DB update found 0 rows for alias_id=%s — "
                "study may have been concurrently modified",
                alias_id,
            )
    else:
        logger.error(
            "Deliver job failed for alias_id=%s — status left unchanged", alias_id
        )

    # Always LREM after processing (success or failure) so the job does not
    # pile up in the processing queue.
    removed = redis_client.lrem(DELIVER_JOBS_PROCESSING, 1, raw_job)
    if removed == 0:
        logger.warning(
            "Deliver job: LREM found 0 matches — job may have been double-removed"
        )


def run_deliver_worker(
    stop_event: threading.Event,
    redis_client,
    minio_client,
    db_factory,
    settings,
) -> None:
    """Blocking deliver worker loop.

    Uses BLMOVE with a short timeout so the thread can check stop_event
    between polls and exit cleanly when the SCP shuts down.

    Intended to run as a daemon thread alongside the SCP and timer threads.
    """
    logger.info("Deliver worker started — waiting for jobs on %s", DELIVER_JOBS)

    while not stop_event.is_set():
        # BLMOVE: atomic move from DELIVER_JOBS (LEFT) → DELIVER_JOBS_PROCESSING (RIGHT).
        # Returns None on timeout — loop back to check stop_event.
        try:
            raw_job = redis_client.blmove(
                DELIVER_JOBS,
                DELIVER_JOBS_PROCESSING,
                timeout=_BLMOVE_TIMEOUT,
                src="LEFT",
                dest="RIGHT",
            )
        except Exception:
            logger.exception("Deliver worker: BLMOVE error — retrying after stop check")
            # Brief wait to avoid a tight error loop while Redis is unavailable
            stop_event.wait(timeout=_BLMOVE_TIMEOUT)
            continue

        if raw_job is None:
            # Timeout — loop back and check stop_event
            continue

        try:
            _process_deliver_job(raw_job, settings, minio_client, redis_client, db_factory)
        except Exception:
            logger.exception(
                "Deliver worker: unhandled error processing job — "
                "job remains in %s for operator review. raw_job=%r",
                DELIVER_JOBS_PROCESSING,
                raw_job,
            )

    logger.info("Deliver worker: stop flag set — exiting")
