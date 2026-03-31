"""Redis (Valkey) client singleton for the gateway.

Used exclusively to enqueue restore_jobs. The gateway does not consume any queue.

Usage in lifespan:
    redis_client.init(settings.redis_url)

Usage in route handlers (via dependency injection):
    client: redis.Redis = Depends(redis_client.get_client)
"""

import redis as _redis

_client: _redis.Redis | None = None


def init(url: str) -> None:
    global _client
    pool = _redis.ConnectionPool.from_url(url, decode_responses=True)
    _client = _redis.Redis(connection_pool=pool)


def get_client() -> _redis.Redis:
    """FastAPI dependency — returns the active Redis client.

    In tests, override this dependency to inject a mock client.
    """
    if _client is None:
        raise RuntimeError("Redis client not initialised — ensure lifespan ran")
    return _client
