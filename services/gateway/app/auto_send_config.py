"""In-process auto-send configuration store for the gateway.

Manages the automatic DICOM forwarding settings that control whether studies
are forwarded after anonymisation and to which PACS destination.

Usage:
    # During lifespan startup:
    await auto_send_config.seed_from_env(pool, {
        "mode": settings.auto_send_mode,
        "destination_ae": settings.auto_send_ae,
        "destination_host": settings.auto_send_host,
        "destination_port": settings.auto_send_port,
    })

    # In route handlers:
    cfg = auto_send_config.get()

    # When PATCH /config/auto-send is called:
    await auto_send_config.update(pool, mode, destination_ae, destination_host, destination_port)
"""

import asyncpg

_KEY_MODE = "auto_send_mode"
_KEY_AE = "auto_send_ae"
_KEY_HOST = "auto_send_host"
_KEY_PORT = "auto_send_port"

VALID_MODES = ("off", "same_pacs", "custom_pacs")

_cached: dict = {
    "mode": "off",
    "destination_ae": "",
    "destination_host": "",
    "destination_port": "0",
}


def get() -> dict:
    """Return the current in-process auto-send configuration."""
    return dict(_cached)


async def seed_from_env(pool: asyncpg.Pool, defaults: dict) -> None:
    """Seed the DB with defaults if no rows exist yet; populate the in-process cache.

    Called once during lifespan startup. If rows already exist in
    platform_settings (set by a previous run), the defaults are ignored and
    the existing DB values are loaded into cache.
    """
    global _cached
    async with pool.acquire() as conn:
        keys_and_defaults = [
            (_KEY_MODE, defaults.get("mode", "off")),
            (_KEY_AE, defaults.get("destination_ae", "")),
            (_KEY_HOST, defaults.get("destination_host", "")),
            (_KEY_PORT, defaults.get("destination_port", "0")),
        ]
        result = {}
        async with conn.transaction():
            for key, default_value in keys_and_defaults:
                await conn.execute(
                    """
                    INSERT INTO platform_settings (key, value)
                    VALUES ($1, $2)
                    ON CONFLICT (key) DO NOTHING
                    """,
                    key,
                    default_value,
                )
                row = await conn.fetchrow(
                    "SELECT value FROM platform_settings WHERE key = $1",
                    key,
                )
                result[key] = row["value"]

    _cached = {
        "mode": result[_KEY_MODE],
        "destination_ae": result[_KEY_AE],
        "destination_host": result[_KEY_HOST],
        "destination_port": result[_KEY_PORT],
    }


async def update(
    pool: asyncpg.Pool,
    mode: str,
    destination_ae: str,
    destination_host: str,
    destination_port: str,
) -> None:
    """Persist new config to DB and update the in-process cache immediately."""
    global _cached
    async with pool.acquire() as conn:
        async with conn.transaction():
            for key, value in [
                (_KEY_MODE, mode),
                (_KEY_AE, destination_ae),
                (_KEY_HOST, destination_host),
                (_KEY_PORT, destination_port),
            ]:
                await conn.execute(
                    """
                    INSERT INTO platform_settings (key, value)
                    VALUES ($1, $2)
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                    """,
                    key,
                    value,
                )
    _cached = {
        "mode": mode,
        "destination_ae": destination_ae,
        "destination_host": destination_host,
        "destination_port": destination_port,
    }
