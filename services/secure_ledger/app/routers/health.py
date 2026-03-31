"""Health router for the Secure Ledger service.

Readiness check probes the asyncpg pool to confirm DB connectivity.
"""

from fastapi import APIRouter, Request

from shared.health import make_health_router


def make_ledger_health_router(app) -> APIRouter:
    """Return a health router with a DB readiness probe.

    The probe is a closure over `app` so it can access `app.state.db_pool`
    which is only populated after the lifespan has run.
    """

    async def _db_probe() -> bool:
        async with app.state.db_pool.acquire() as conn:
            await conn.execute("SELECT 1")
        return True

    return make_health_router("secure-ledger", checks={"db": _db_probe})
