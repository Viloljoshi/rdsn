"""Auth service ASGI application factory.

configure_logging() called at module level — single-worker uvicorn only.
See gateway/app/main.py docstring for multi-worker caveat.
"""

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI

from shared.health import make_health_router
from shared.logging import configure_logging
from shared.metrics import make_instrumentator

from .config import AuthSettings
from .routers.auth import router as auth_router

settings = AuthSettings()
configure_logging(level=settings.log_level, service_name=settings.service_name)

instrumentator = make_instrumentator(service_name="auth", subsystem="auth")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield  # No persistent connections to open/close for the auth service


def create_app() -> FastAPI:
    app = FastAPI(
        title="DICOM Platform — Auth Service",
        description="Demo-scoped JWT issuance for two hardcoded users.",
        version="0.1.0",
        lifespan=lifespan,
    )

    instrumentator.instrument(app)
    instrumentator.expose(app, include_in_schema=False)

    health_router = make_health_router("auth")
    app.include_router(health_router)
    app.include_router(auth_router)

    return app


app = create_app()
