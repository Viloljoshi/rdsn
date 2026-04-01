"""Audit Log Service ASGI application factory.

FastAPI service on port 8005. Accepts append-only audit event writes from
internal services and exposes a paginated read endpoint.

Usage (Docker CMD):
    uvicorn app.main:app --host 0.0.0.0 --port 8005

Usage (local dev):
    uv run uvicorn app.main:app --host 0.0.0.0 --port 8005 --reload
"""

from contextlib import asynccontextmanager
from typing import AsyncIterator

import asyncpg
from fastapi import FastAPI

from shared.logging import configure_logging
from shared.metrics import make_instrumentator

from .config import AuditSettings
from .routers.events import router as events_router
from .routers.health import make_audit_health_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: AuditSettings = app.state.settings
    app.state.db_pool = await asyncpg.create_pool(
        settings.database_url,
        min_size=2,
        max_size=10,
        connection_timeout=10,
    )
    yield
    await app.state.db_pool.close()


def create_app() -> FastAPI:
    settings = AuditSettings()
    configure_logging(level=settings.log_level, service_name=settings.service_name)

    app = FastAPI(
        title="DICOM Platform — Audit Log",
        description="Internal append-only audit event log.",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if settings.env == "production" else "/docs",
        redoc_url=None if settings.env == "production" else "/redoc",
    )

    app.state.settings = settings

    instrumentator = make_instrumentator(service_name="audit-log", subsystem="audit_log")
    instrumentator.instrument(app)
    instrumentator.expose(app, include_in_schema=False)

    app.include_router(make_audit_health_router(app))
    app.include_router(events_router)

    return app


app = create_app()
