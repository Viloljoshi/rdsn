"""Gateway ASGI application factory.

configure_logging() is called at module level so that uvicorn startup log lines
(bind address, worker count) pass through structlog before the ASGI app accepts
any requests.

NOTE: module-level configure_logging() is safe for single-worker uvicorn only.
If --workers N is introduced, move configure_logging() into the lifespan
context manager so it fires per-worker after fork.
"""

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI

from shared.logging import configure_logging
from shared.metrics import make_instrumentator
from shared.middleware import RequestContextMiddleware

from .config import GatewaySettings
from .routers.health import health_router

settings = GatewaySettings()

# Module-level: safe for single-worker uvicorn only (see docstring above)
configure_logging(level=settings.log_level, service_name=settings.service_name)

instrumentator = make_instrumentator(service_name="gateway", subsystem="gateway")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    # Phase 2+: close db_pool, redis client here


def create_app() -> FastAPI:
    app = FastAPI(
        title="DICOM Platform — API Gateway",
        description="Central API gateway for the DICOM PHI/PII anonymisation platform.",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if settings.env == "production" else "/docs",
        redoc_url=None if settings.env == "production" else "/redoc",
    )

    # instrument() registers metrics collectors; expose() adds the /metrics route.
    # Both called eagerly in create_app() for testability — ASGITransport in tests
    # does not trigger ASGI lifespan events, so lifespan-based expose() would 404.
    instrumentator.instrument(app)
    instrumentator.expose(app, include_in_schema=False)

    app.add_middleware(RequestContextMiddleware)
    app.include_router(health_router)

    return app


# ASGI entry point — referenced by uvicorn CMD: app.main:app
app = create_app()
