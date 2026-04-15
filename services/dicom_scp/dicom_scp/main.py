"""DICOM SCP entry point.

Standalone blocking service — NOT a FastAPI/uvicorn app. pynetdicom's
AE.start_server(block=False) returns a ThreadedAssociationServer; each
incoming association runs in its own OS thread. The main thread then runs
the background timer loop and handles graceful shutdown on KeyboardInterrupt.

Embedding the SCP in an async event loop would cause two event loops to
compete for the same thread — block=False avoids that.

Usage (Docker CMD):
    python -m dicom_scp.main

Usage (local dev):
    uv run python -m dicom_scp.main
"""

import contextlib
import json
import logging
import signal
import threading
from collections import defaultdict

import psycopg2
import redis
from minio import Minio
from pynetdicom import AE, AllStoragePresentationContexts, build_context, evt
from pynetdicom.sop_class import Verification

# AllStoragePresentationContexts only includes uncompressed transfer syntaxes
# (Implicit VR LE, Explicit VR LE). Rebuild every storage context with the
# full set of common compressed syntaxes so the SCP accepts JPEG, JPEG 2000,
# JPEG-LS, and RLE studies from PACS systems or simulators.
_TRANSFER_SYNTAXES = [
    "1.2.840.10008.1.2",       # Implicit VR Little Endian
    "1.2.840.10008.1.2.1",     # Explicit VR Little Endian
    "1.2.840.10008.1.2.4.50",  # JPEG Baseline (Process 1)
    "1.2.840.10008.1.2.4.51",  # JPEG Extended (Process 2 & 4)
    "1.2.840.10008.1.2.4.70",  # JPEG Lossless (Process 14, SV1)
    "1.2.840.10008.1.2.4.80",  # JPEG-LS Lossless
    "1.2.840.10008.1.2.4.81",  # JPEG-LS Near-Lossless
    "1.2.840.10008.1.2.4.90",  # JPEG 2000 Lossless Only
    "1.2.840.10008.1.2.4.91",  # JPEG 2000
    "1.2.840.10008.1.2.5",     # RLE Lossless
]
_ALL_STORAGE_CONTEXTS = [
    build_context(cx.abstract_syntax, _TRANSFER_SYNTAXES)
    for cx in AllStoragePresentationContexts
]

from shared.logging import configure_logging
from shared.study_status import StudyStatus

from .audit_client import AuditClient
from .config import DicomScpSettings
from .deliver import run_deliver_worker
from .handler import (
    make_aborted_handler,
    make_released_handler,
    make_store_handler,
)

logger = logging.getLogger(__name__)


def _run_timer_loop(
    stop_event: threading.Event,
    settings: DicomScpSettings,
    redis_client,
    db_factory,
    audit_client=None,
) -> None:
    """Background timer: queue 'receiving' studies idle past the threshold.

    Runs every completion_timer_interval_seconds. Uses stop_event.wait() for
    clean shutdown rather than time.sleep(), so the thread wakes immediately
    when the stop flag is set.
    """
    interval = settings.completion_timer_interval_seconds
    threshold = settings.completion_timer_idle_threshold_minutes
    org_id = settings.org_id

    logger.info(
        "Timer loop started (interval=%ds, idle_threshold=%dm)",
        interval, threshold,
    )

    while not stop_event.wait(timeout=interval):
        logger.debug("Timer loop: checking for idle 'receiving' studies")
        try:
            with contextlib.closing(db_factory()) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT study_instance_uid
                        FROM studies
                        WHERE org_id = %s
                          AND status = %s
                          AND last_file_received_at < now() - (%s * INTERVAL '1 minute')
                        """,
                        (org_id, StudyStatus.receiving, threshold),
                    )
                    rows = cur.fetchall()

            if not rows:
                logger.debug("Timer loop: no idle studies found")
                continue

            study_uids = {row[0] for row in rows}
            logger.info(
                "Timer loop: found %d idle study(s) to enqueue: %s",
                len(study_uids), study_uids,
            )

            # Import here to avoid circular-import at module level; handler module
            # only imports from shared — no cycles in practice.
            from .handler import _enqueue_studies  # noqa: PLC0415
            _enqueue_studies(study_uids, redis_client, db_factory, org_id, audit_client)

        except Exception:
            logger.exception("Timer loop: error during idle study check")

    logger.info("Timer loop: stop flag set — exiting")


def _build_ae_and_handlers(
    settings: DicomScpSettings,
    minio_client,
    redis_client,
    db_factory,
    assoc_registry: dict,
    registry_lock: threading.Lock,
    audit_client=None,
):
    """Configure a pynetdicom ApplicationEntity and return it with its handler list."""
    ae = AE(ae_title=settings.dicom_ae_title)

    # Accept all standard Storage SOP Classes with compressed transfer syntaxes.
    # Demo scope: no AE Title allowlist — any PACS can C-STORE.
    ae.supported_contexts = _ALL_STORAGE_CONTEXTS
    # Add Verification SOP Class so C-ECHO association requests are accepted.
    # Required for PACS connectivity tests and the Docker healthcheck probe.
    ae.add_supported_context(Verification)

    store_handler = make_store_handler(
        settings, minio_client, redis_client, db_factory,
        assoc_registry, registry_lock,
    )
    released_handler = make_released_handler(
        settings, assoc_registry, registry_lock, redis_client, db_factory, audit_client,
    )
    aborted_handler = make_aborted_handler(
        settings, assoc_registry, registry_lock, redis_client, db_factory, audit_client,
    )

    handlers = [
        (evt.EVT_C_STORE, store_handler),
        (evt.EVT_C_ECHO, lambda event: 0x0000),  # Always acknowledge C-ECHO
        (evt.EVT_RELEASED, released_handler),
        (evt.EVT_ABORTED, aborted_handler),
    ]

    return ae, handlers


def main() -> None:
    settings = DicomScpSettings()
    configure_logging(level=settings.log_level, service_name=settings.service_name)

    logger.info(
        "DICOM SCP starting on port %d (AE Title: %s, org: %s)",
        settings.dicom_port,
        settings.dicom_ae_title,
        settings.org_id,
    )

    minio_client = Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=settings.minio_secure,
    )

    redis_pool = redis.ConnectionPool.from_url(settings.redis_url, decode_responses=False)
    redis_client = redis.Redis(connection_pool=redis_pool)

    def db_factory():
        """Return a fresh psycopg2 connection per C-STORE handler invocation.

        psycopg2 connections are not thread-safe; pynetdicom spawns one thread
        per association, so each handler call must get its own connection.
        A ThreadedConnectionPool (min=2, max=10) is a natural upgrade path when
        connection overhead becomes measurable under load.
        """
        return psycopg2.connect(settings.database_url)

    # Per-association registry: id(assoc) → set of study_instance_uid strings.
    # Populated by EVT_C_STORE; consumed (popped) by EVT_RELEASED/EVT_ABORTED.
    # Protected by registry_lock because handlers for different associations
    # run concurrently on separate OS threads.
    assoc_registry: dict = defaultdict(set)
    registry_lock = threading.Lock()

    audit_client = AuditClient(base_url=settings.audit_log_url)

    ae, handlers = _build_ae_and_handlers(
        settings, minio_client, redis_client, db_factory,
        assoc_registry, registry_lock, audit_client,
    )

    # Start SCP in non-blocking mode — frees the main thread for background loops.
    logger.info("DICOM SCP listening on 0.0.0.0:%d", settings.dicom_port)
    scp = ae.start_server(
        ("0.0.0.0", settings.dicom_port),
        evt_handlers=handlers,
        block=False,
    )

    # Shared stop event — signals both daemon threads to exit cleanly.
    stop_event = threading.Event()

    # Timer daemon thread — enqueues 'receiving' studies idle past the threshold.
    timer_thread = threading.Thread(
        target=_run_timer_loop,
        args=(stop_event, settings, redis_client, db_factory, audit_client),
        daemon=True,
        name="scp-timer",
    )
    timer_thread.start()

    # Deliver SCU daemon thread — drains DELIVER_JOBS and pushes files via C-STORE.
    deliver_thread = threading.Thread(
        target=run_deliver_worker,
        args=(stop_event, redis_client, minio_client, db_factory, settings),
        daemon=True,
        name="scp-deliver",
    )
    deliver_thread.start()

    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())

    try:
        # Block main thread until interrupted; daemon threads exit automatically.
        stop_event.wait()
    except KeyboardInterrupt:
        logger.info("DICOM SCP: KeyboardInterrupt — shutting down")
    finally:
        stop_event.set()
        scp.shutdown()
        audit_client.close()
        logger.info("DICOM SCP: shutdown complete")


if __name__ == "__main__":
    main()
