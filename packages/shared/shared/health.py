"""Health router factory for liveness and readiness endpoints.

Two-endpoint model:
  GET /health/live   — Liveness: is the process alive? Never checks deps.
                       Kubernetes uses this to decide whether to restart.
  GET /health/ready  — Readiness: are all dependencies reachable?
                       Kubernetes/Compose use this to gate traffic.
"""

from collections.abc import Awaitable, Callable

from fastapi import APIRouter
from fastapi.responses import JSONResponse


def make_health_router(
    service_name: str,
    checks: dict[str, Callable[[], Awaitable[bool]]] | None = None,
) -> APIRouter:
    """Return an APIRouter with /health/live and /health/ready endpoints.

    Args:
        service_name: Included in response body for easy identification.
        checks: Optional dict of {name: async_callable} dependency probes.
                Each callable must return True (healthy) or raise/return False.
    """
    router = APIRouter(tags=["health"])
    _checks = checks or {}

    @router.get("/health/live", include_in_schema=True)
    async def liveness() -> dict:
        return {"status": "ok", "service": service_name}

    @router.get("/health/ready", include_in_schema=True)
    async def readiness() -> JSONResponse:
        results: dict[str, bool] = {}
        all_healthy = True

        for name, check in _checks.items():
            try:
                ok = await check()
                results[name] = bool(ok)
                if not ok:
                    all_healthy = False
            except Exception:
                results[name] = False
                all_healthy = False

        status_code = 200 if all_healthy else 503
        body = {
            "status": "ok" if all_healthy else "degraded",
            "service": service_name,
        }
        if results:
            body["checks"] = results  # type: ignore[assignment]

        return JSONResponse(content=body, status_code=status_code)

    return router
