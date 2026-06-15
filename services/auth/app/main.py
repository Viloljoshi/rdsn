"""Auth service ASGI application factory.

configure_logging() called at module level — single-worker uvicorn only.
See gateway/app/main.py docstring for multi-worker caveat.
"""

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI

from shared.health import make_health_router
from shared.logging import configure_logging
from shared.metrics import make_instrumentator

from . import db, users_store
from .config import AuthSettings
from .routers.auth import router as auth_router
from .routers.users import router as users_router

settings = AuthSettings()
configure_logging(level=settings.log_level, service_name=settings.service_name)

instrumentator = make_instrumentator(service_name="auth", subsystem="auth")

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool = await db.create_pool(settings.database_url)
    # Ensure the table exists and the built-in accounts are present so login
    # works on a fresh deploy even before migration 008 is applied manually.
    await users_store.ensure_schema(pool)
    await users_store.seed_default_users(
        pool,
        org_id=settings.demo_org_id,
        admin_hash=settings.auth_admin_password_hash,
        readonly_hash=settings.auth_readonly_password_hash,
    )
    logger.info("auth service ready — users table seeded")
    yield
    await db.close_pool()


def create_app() -> FastAPI:
    app = FastAPI(
        title="RadiantShield — Auth Service",
        description="JWT issuance and user management backed by the users table.",
        version="0.1.0",
        lifespan=lifespan,
    )

    instrumentator.instrument(app)
    instrumentator.expose(app, include_in_schema=False)

    health_router = make_health_router("auth")
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(users_router)

    return app


app = create_app()
