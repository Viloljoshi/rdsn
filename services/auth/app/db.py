"""asyncpg connection pool for the auth service.

The auth service reads and writes the `users` table in the alias_ledger
database (the same DB the gateway uses). Login verifies credentials against
this table; the internal /internal/users endpoints manage accounts.

Usage in lifespan:
    await db.create_pool(settings.database_url)
    yield
    await db.close_pool()
"""

import asyncpg

_pool: asyncpg.Pool | None = None


async def create_pool(dsn: str) -> asyncpg.Pool:
    global _pool
    _pool = await asyncpg.create_pool(dsn, min_size=1, max_size=5)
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
