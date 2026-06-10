"""Deliver SCU worker — sends anonymised DICOM files to a remote PACS.

Consumed queue: DELIVER_JOBS (BLMOVE loop, same pattern as anon_engine/main.py)

Two delivery protocols are supported, selected per job:
    cstore   — DICOM C-STORE SCU push to the destination PACS AE
    dicomweb — DICOMweb STOW-RS HTTPS POST to the destination's /studies endpoint

Job payload schema::

    {
        "org_id": "demo-org",
        "alias_id": "550e8400-e29b-41d4-a716-446655440000",
        "protocol": "cstore",                  # "cstore" (default) | "dicomweb"
        "destination_ae": "REMOTE_PACS",       # cstore only
        "destination_host": "pacs.example.com",# cstore only
        "destination_port": 11112,             # cstore only
        "destination_url": "https://...",      # dicomweb only (STOW-RS base URL)
        "actor": "user@example.com"
    }

Processing steps:
1. Dequeue job via BLMOVE (atomic pickup).
2. List all objects under ``anonymised/{org_id}/{alias_id}/`` in MinIO and load
   their bytes.
3. Dispatch by protocol — C-STORE SCU or DICOMweb STOW-RS (shared.egress).
4. On full success: advance DB status to ``delivered``, LREM from processing queue.
5. On any failure: log error, leave status unchanged, LREM from processing queue
   (job stays visible in DELIVER_JOBS_PROCESSING for operator inspection).

The worker runs as a daemon thread inside the dicom_scp process and shares the
process-level Redis / MinIO / DB factory with the SCP and timer threads.
"""

import contextlib
import json
import logging
import threading

from shared.egress import send_cstore, send_dicomweb
from shared.event_publisher import publish_study_status
from shared.queue_names import DELIVER_JOBS, DELIVER_JOBS_PROCESSING
from shared.study_status import StudyStatus

logger = logging.getLogger(__name__)

# How long (seconds) to block on BLMOVE before looping back to check stop_event.
_BLMOVE_TIMEOUT = 5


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
    protocol = job.get("protocol", "cstore")
    destination_ae = job.get("destination_ae")
    destination_host = job.get("destination_host")
    destination_port = job.get("destination_port")
    destination_url = job.get("destination_url")
    actor = job.get("actor", "unknown")

    if protocol == "dicomweb":
        target_desc = f"STOW-RS {destination_url}"
    else:
        target_desc = f"{destination_ae}@{destination_host}:{destination_port}"
    logger.info(
        "Deliver job started: alias_id=%s org=%s protocol=%s → %s actor=%s",
        alias_id, org_id, protocol, target_desc, actor,
    )

    # ── Enumerate and load anonymised files ───────────────────────────────────
    prefix = f"{org_id}/{alias_id}/"
    objects = list(minio_client.list_objects("anonymised", prefix=prefix, recursive=True))

    if not objects:
        logger.warning(
            "Deliver job: no files found under anonymised/%s — skipping delivery, "
            "leaving status unchanged",
            prefix,
        )
        redis_client.lrem(DELIVER_JOBS_PROCESSING, 1, raw_job)
        return

    files: list[bytes] = []
    for obj in objects:
        response = minio_client.get_object("anonymised", obj.object_name)
        try:
            files.append(response.read())
        finally:
            response.close()
            response.release_conn()

    logger.info(
        "Deliver job: loaded %d file(s) under anonymised/%s to send via %s",
        len(files), prefix, protocol,
    )

    # ── Dispatch by protocol (shared egress implementation) ────────────────────
    success = True
    try:
        if protocol == "dicomweb":
            if not destination_url:
                raise RuntimeError(
                    "deliver job: protocol=dicomweb but destination_url is empty"
                )
            send_dicomweb(files, destination_url, None)
        elif protocol == "cstore":
            if not (destination_ae and destination_host and destination_port):
                raise RuntimeError(
                    "deliver job: protocol=cstore requires destination_ae/host/port"
                )
            send_cstore(
                files,
                destination_ae,
                destination_host,
                int(destination_port),
                calling_ae_title=settings.dicom_ae_title,
            )
        else:
            raise RuntimeError(f"deliver job: unknown protocol {protocol!r}")
    except Exception:
        logger.exception(
            "Deliver job: %s delivery failed for alias_id=%s — leaving status unchanged",
            protocol, alias_id,
        )
        success = False

    # ── Advance status or log failure ─────────────────────────────────────────
    if success:
        updated = _advance_to_delivered(db_factory, org_id, alias_id)
        if updated:
            logger.info(
                "Deliver job complete: alias_id=%s → status=delivered", alias_id
            )
            publish_study_status(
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
