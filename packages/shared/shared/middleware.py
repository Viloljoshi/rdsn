"""Request context middleware for HIPAA-compliant per-request correlation.

Binds request_id, method, and path to the structlog context for every request.
Does NOT log query strings — query parameters may contain PHI.

The request_id is either taken from the incoming X-Request-ID header (for
propagation across service calls) or generated as a new UUID4.
"""

import uuid

import structlog
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

logger = structlog.get_logger(__name__)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Bind per-request context to structlog and propagate X-Request-ID."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        # Clear any context left from a previous request in this worker.
        # Critical for async workers where coroutines from different requests
        # may interleave — without this, context leaks across requests.
        structlog.contextvars.clear_contextvars()

        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())

        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            method=request.method,
            # path only — NOT request.url (which includes query string / PHI)
            path=request.url.path,
        )

        response = await call_next(request)

        logger.info(
            "request_completed",
            status_code=response.status_code,
        )

        response.headers["X-Request-ID"] = request_id
        return response
