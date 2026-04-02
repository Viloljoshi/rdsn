"""In-process webhook URL configuration store for the gateway.

The gateway is the only service that reads the webhook URL from the database
(to support the admin dashboard Settings page). All other services continue
to use the PACS_WEBHOOK_URL environment variable.

Usage:
    # During lifespan startup:
    await webhook_config.seed_from_env(pool, default_url)

    # In route handlers that call publish_study_status:
    url = webhook_config.get()

    # When PATCH /config/webhook-url is called:
    await webhook_config.update(pool, new_url)
"""

import asyncpg

_SETTING_KEY = "pacs_webhook_url"
_cached_url: str = ""


def get() -> str:
    """Return the current in-process webhook URL (empty string = no-op)."""
    return _cached_url


async def seed_from_env(pool: asyncpg.Pool, env_url: str) -> None:
    """Seed the DB with env_url if no row exists yet; populate the in-process cache.

    Called once during lifespan startup. If a row already exists in
    platform_settings (set by a previous run), the env_url is ignored and
    the existing DB value is loaded into cache.
    """
    global _cached_url
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT value FROM platform_settings WHERE key = $1",
            _SETTING_KEY,
        )
        if row is None and env_url:
            await conn.execute(
                "INSERT INTO platform_settings (key, value) VALUES ($1, $2)",
                _SETTING_KEY,
                env_url,
            )
            _cached_url = env_url
        elif row is not None:
            _cached_url = row["value"]
        else:
            _cached_url = ""


async def update(pool: asyncpg.Pool, new_url: str) -> None:
    """Persist new_url to DB and update the in-process cache immediately."""
    global _cached_url
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO platform_settings (key, value)
            VALUES ($1, $2)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """,
            _SETTING_KEY,
            new_url,
        )
    _cached_url = new_url
