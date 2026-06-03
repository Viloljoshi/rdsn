"""asyncpg connection pool for the gateway.

Usage in lifespan:
    await db.create_pool(settings.database_url)
    yield
    await db.close_pool()

Usage in route handlers (via dependency injection):
    pool: asyncpg.Pool = Depends(db.get_pool)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(...)
"""

import json

import asyncpg

_pool: asyncpg.Pool | None = None


async def _init_connection(conn: asyncpg.Connection) -> None:
    """Register JSON/JSONB codecs so columns are decoded as Python objects."""
    await conn.set_type_codec(
        "jsonb", encoder=json.dumps, decoder=json.loads,
        schema="pg_catalog", format="text",
    )
    await conn.set_type_codec(
        "json", encoder=json.dumps, decoder=json.loads,
        schema="pg_catalog", format="text",
    )


async def create_pool(dsn: str) -> asyncpg.Pool:
    global _pool
    _pool = await asyncpg.create_pool(dsn, init=_init_connection)
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def get_pool() -> asyncpg.Pool:
    """FastAPI dependency — returns the active pool.

    Raises RuntimeError if the pool has not been initialised (lifespan not run).
    In tests, override this dependency to inject a mock pool.
    """
    if _pool is None:
        raise RuntimeError("DB pool not initialised — ensure lifespan ran")
    return _pool
