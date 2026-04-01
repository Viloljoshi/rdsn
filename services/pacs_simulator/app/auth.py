"""Auto-authentication module for the PACS Simulator.

Obtains and caches a JWT from the platform gateway using admin credentials
read from environment variables. Thread-safe; re-authenticates transparently
when the token expires (401 response from gateway).

Usage::

    token = get_token()            # Returns cached token, authenticates on first call
    reauthenticate()               # Force re-auth (called after 401 response)
"""

import logging
import threading

import requests

from . import config

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_token: str | None = None


def get_token() -> str:
    """Return the current JWT, authenticating first if necessary."""
    global _token
    with _lock:
        if _token is None:
            _token = _authenticate()
        return _token


def reauthenticate() -> str:
    """Discard the cached token and obtain a fresh one.

    Called automatically when a gateway request returns 401.
    """
    global _token
    with _lock:
        _token = None
        _token = _authenticate()
        return _token


def _authenticate() -> str:
    """POST to /auth/token and return the access token string.

    Raises ``RuntimeError`` if the request fails or credentials are rejected.
    """
    url = f"{config.GATEWAY_URL}/auth/token"
    try:
        response = requests.post(
            url,
            data={
                "grant_type": "password",
                "username": config.ADMIN_USERNAME,
                "password": config.get_admin_password(),
            },
            timeout=10,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"Cannot reach gateway at {url}: {exc}") from exc

    if response.status_code == 401:
        raise RuntimeError(
            "Gateway rejected admin credentials. "
            "Check ADMIN_USERNAME and ADMIN_PASSWORD environment variables."
        )
    if not response.ok:
        raise RuntimeError(
            f"Unexpected response from {url}: {response.status_code} {response.text[:200]}"
        )

    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError(
            f"Gateway auth endpoint returned non-JSON response: {response.text[:200]}"
        ) from exc
    token = data.get("access_token")
    if not token:
        raise RuntimeError(f"No access_token in gateway response: {data}")

    logger.info("Authenticated as %s", config.ADMIN_USERNAME)
    return token
