"""DICOM SCP entry point.

Standalone blocking service — NOT a FastAPI/uvicorn app. pynetdicom's
AE.start_server(block=True) owns the main thread and spawns an OS thread
per incoming C-STORE association. Embedding it in an async event loop would
cause two event loops to compete for the same thread.

Usage (Docker CMD):
    python -m dicom_scp.main

Usage (local dev):
    uv run python -m dicom_scp.main
"""

import logging

import psycopg2
import redis
from minio import Minio
from pynetdicom import AE, AllStoragePresentationContexts, evt

from shared.logging import configure_logging

from .config import DicomScpSettings
from .handler import make_store_handler

settings = DicomScpSettings()
configure_logging(level=settings.log_level, service_name=settings.service_name)

logger = logging.getLogger(__name__)


def _build_ae_and_handlers(settings: DicomScpSettings, minio_client, redis_client, db_factory):
    """Configure a pynetdicom ApplicationEntity and return it with its handler list."""
    ae = AE(ae_title=settings.dicom_ae_title)

    # Accept all standard Storage SOP Classes with all supported transfer syntaxes.
    # Demo scope: no AE Title allowlist — any PACS can C-STORE.
    ae.supported_contexts = AllStoragePresentationContexts

    handler = make_store_handler(settings, minio_client, redis_client, db_factory)
    handlers = [(evt.EVT_C_STORE, handler)]

    return ae, handlers


def main() -> None:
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

    ae, handlers = _build_ae_and_handlers(settings, minio_client, redis_client, db_factory)

    logger.info("DICOM SCP listening on 0.0.0.0:%d", settings.dicom_port)
    ae.start_server(
        ("0.0.0.0", settings.dicom_port),
        evt_handlers=handlers,
        block=True,
    )


if __name__ == "__main__":
    main()
