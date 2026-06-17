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

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from shared.logging import configure_logging
from shared.metrics import make_instrumentator
from shared.middleware import RequestContextMiddleware

from . import auto_send_config, db, minio_client, redis_client, webhook_config
from .config import GatewaySettings
from .routers.admin import router as admin_router
from .routers.audit import router as audit_router
from .routers.auth_proxy import router as auth_proxy_router
from .routers.cli_package import router as cli_package_router
from .routers.config import router as config_router
from .routers.destinations import router as destinations_router
from .routers.edge_ingest import router as edge_ingest_router
from .routers.health import health_router
from .routers.profiles import router as profiles_router
from .routers.results import router as results_router
from .routers.review import router as review_router
from .routers.routing_rules import router as routing_rules_router
from .routers.studies import router as studies_router
from .routers.users import router as users_router

settings = GatewaySettings()

# Module-level: safe for single-worker uvicorn only (see docstring above)
configure_logging(level=settings.log_level, service_name=settings.service_name)

instrumentator = make_instrumentator(service_name="gateway", subsystem="gateway")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool = await db.create_pool(settings.database_url)
    minio_client.init(
        settings.minio_endpoint,
        settings.minio_access_key,
        settings.minio_secret_key,
        settings.minio_secure,
    )
    redis_client.init(settings.redis_url)
    await webhook_config.seed_from_env(pool, settings.pacs_webhook_url)
    await auto_send_config.seed_from_env(pool, {
        "mode": settings.auto_send_mode,
        "destination_ae": settings.auto_send_ae,
        "destination_host": settings.auto_send_host,
        "destination_port": settings.auto_send_port,
    })
    yield
    await db.close_pool()
    if redis_client._client is not None:
        redis_client._client.close()


def create_app() -> FastAPI:
    app = FastAPI(
        title="RadiantShield — API Gateway",
        description="Central API gateway for the RadiantShield PHI/PII anonymisation platform.",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if settings.env == "production" else "/docs",
        redoc_url=None if settings.env == "production" else "/redoc",
        openapi_url="/openapi.json",
    )

    # Normalise auth and validation error responses to the canonical error envelope.
    @app.exception_handler(HTTPException)
    async def _http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": "http_error", "message": exc.detail}},
            headers=getattr(exc, "headers", None) or {},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        msg = first.get("msg", "Validation error")
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "validation_error", "message": msg}},
        )

    # instrument() registers metrics collectors; expose() adds the /metrics route.
    # Both called eagerly in create_app() for testability — ASGITransport in tests
    # does not trigger ASGI lifespan events, so lifespan-based expose() would 404.
    instrumentator.instrument(app)
    instrumentator.expose(app, include_in_schema=False)

    # CORS must be added before other middleware and before routing.
    # allow_credentials=True forbids wildcard origins — must be explicit list.
    # frontend_origin supports comma-separated values for multi-origin setups.
    origins = [o.strip() for o in settings.frontend_origin.split(",")]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.add_middleware(RequestContextMiddleware)

    # Unprotected routers (no JWT required)
    app.include_router(health_router)
    app.include_router(auth_proxy_router)

    # Protected routers (JWT required via router-level dependency)
    app.include_router(studies_router)
    app.include_router(edge_ingest_router)
    app.include_router(cli_package_router)
    app.include_router(audit_router)
    app.include_router(config_router)
    app.include_router(destinations_router)
    app.include_router(routing_rules_router)
    app.include_router(profiles_router)
    # User management — granular RBAC enforced per-route via require_permission
    app.include_router(users_router)
    # Webhook endpoint — no JWT auth, uses its own HMAC/bearer per-destination auth
    app.include_router(results_router)
    # Review workflow — approve/reject PHI-flagged studies (admin only for mutations)
    app.include_router(review_router)
    # Demo tooling — 404s unless DEMO_MODE=true
    app.include_router(admin_router)

    return app


# ASGI entry point — referenced by uvicorn CMD: app.main:app
app = create_app()
