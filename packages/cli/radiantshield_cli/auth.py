"""JWT acquisition + caching against the gateway's ``POST /auth/token``.

The token is cached at ``~/.radiantshield/token`` (mode ``0600``) so subsequent
commands reuse it without re-prompting. ``api.GatewayClient`` consumes these
helpers and transparently re-logs-in on a 401.
"""

from __future__ import annotations

import os
import getpass

import httpx

from .config import Config


class AuthError(RuntimeError):
    """Raised when login fails (bad credentials, gateway unreachable, etc.)."""


class MissingCredentialsError(AuthError):
    """Raised when no password is available at all — a setup gap, distinct from
    an actual authentication failure. ``doctor`` treats this as a warning."""


def _resolve_password(cfg: Config, *, interactive: bool) -> str:
    if cfg.password:
        return cfg.password
    env = os.environ.get("RS_PASSWORD")
    if env:
        return env
    if interactive:
        return getpass.getpass(f"Password for {cfg.username}@{cfg.gateway_url}: ")
    raise MissingCredentialsError(
        "No password set. Export RS_PASSWORD, add `password` to "
        "~/.radiantshield/config.toml, or run `rshield login` interactively."
    )


def login(cfg: Config, *, interactive: bool = False) -> str:
    """Obtain a fresh JWT and cache it. Returns the token string."""
    password = _resolve_password(cfg, interactive=interactive)
    url = cfg.gateway_url.rstrip("/") + "/auth/token"
    try:
        resp = httpx.post(
            url,
            data={"username": cfg.username, "password": password},
            timeout=15.0,
        )
    except httpx.HTTPError as exc:
        raise AuthError(f"Could not reach gateway at {cfg.gateway_url}: {exc}") from exc

    if resp.status_code != 200:
        raise AuthError(
            f"Login failed ({resp.status_code}) for user {cfg.username!r}: {resp.text[:200]}"
        )
    token = resp.json().get("access_token")
    if not token:
        raise AuthError("Login response did not contain an access_token.")
    cache_token(cfg, token)
    return token


def cache_token(cfg: Config, token: str) -> None:
    cfg.home.mkdir(parents=True, exist_ok=True)
    cfg.token_path.write_text(token, encoding="utf-8")
    try:
        cfg.token_path.chmod(0o600)
    except OSError:
        pass


def load_cached_token(cfg: Config) -> str | None:
    if cfg.token_path.is_file():
        token = cfg.token_path.read_text(encoding="utf-8").strip()
        return token or None
    return None
