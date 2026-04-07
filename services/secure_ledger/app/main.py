"""Secure Ledger ASGI application factory.

Internal-only FastAPI service on port 8004.
Stores and retrieves encrypted PHI↔alias_id mappings using AES-256-GCM.
Not reachable from the frontend network — the `backend` Docker network
(`internal: true`) is the only isolation layer for demo scope.

Usage (Docker CMD):
    uvicorn app.main:app --host 0.0.0.0 --port 8004

Usage (local dev):
    uv run uvicorn app.main:app --host 0.0.0.0 --port 8004 --reload
"""

from contextlib import asynccontextmanager
from typing import AsyncIterator

import asyncpg
from fastapi import FastAPI

from shared.logging import configure_logging
from shared.metrics import make_instrumentator

from .config import LedgerSettings
from .routers.health import make_ledger_health_router
from .routers.internal import router as internal_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: LedgerSettings = app.state.settings
    app.state.db_pool = await asyncpg.create_pool(
        settings.database_url,
        min_size=2,
        max_size=10,
        connection_timeout=10,  # fail fast if Postgres is unreachable at startup
    )
    yield
    await app.state.db_pool.close()


def create_app() -> FastAPI:
    settings = LedgerSettings()
    configure_logging(level=settings.log_level, service_name=settings.service_name)

    app = FastAPI(
        title="DICOM Platform — Secure Ledger",
        description=(
            "Internal service for AES-256-GCM encrypted PHI↔alias_id mapping storage. "
            "Not reachable from the frontend network."
        ),
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if settings.env == "production" else "/docs",
        redoc_url=None if settings.env == "production" else "/redoc",
    )

    # Store settings on app.state so routers can access them via Request.
    app.state.settings = settings

    instrumentator = make_instrumentator(
        service_name="secure-ledger", subsystem="secure_ledger"
    )
    instrumentator.instrument(app)
    instrumentator.expose(app, include_in_schema=False)

    app.include_router(make_ledger_health_router(app))
    app.include_router(internal_router)

    return app


# ASGI entry point — referenced by uvicorn CMD: app.main:app
app = create_app()
