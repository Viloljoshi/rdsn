"""Short-lived cache of the unwrapped ledger key (sudo-style), on by default.

Each ``rshield`` command is a *separate process*, so a PIN entered for one
command would otherwise have to be re-entered for the next. After a successful
PIN entry the *derived data key* — never the PIN itself — is cached in a ``0600``
file with an expiry timestamp, so subsequent commands within the window
(``RS_PIN_TTL`` seconds, default 5 min) skip the prompt.

Security posture (deliberately bounded):
  • Caches the 32-byte DEK, not the PIN. The PIN is never recoverable from disk.
  • The DEK is encrypted at rest with a *machine-bound* key (derived from stable
    host identifiers), so the cache file copied to another box is useless on its
    own — it must be read on the machine that wrote it.
  • The file is ``0600`` and carries an absolute expiry; it is wiped on expiry,
    on any decode/verify failure, and by ``rshield ledger lock``.
  • Tunable/disable-able: ``RS_PIN_TTL`` sets the window; ``RS_PIN_TTL=0`` turns
    caching off entirely (every command prompts).

This trades a sliver of the PIN guarantee for convenience: for the TTL window,
something on disk (readable only on this machine, by this user) can unlock the
ledger. That is the inherent cost of "remember across processes".
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import platform
import time
from pathlib import Path

from .config import Config

logger = logging.getLogger("radiantshield.pin_cache")

# Default time-to-live when the operator opts in without naming a value.
DEFAULT_TTL_SECONDS = 300  # 5 minutes


def ttl_seconds() -> int:
    """Resolved cache TTL. ``RS_PIN_TTL`` (seconds) overrides the default; a
    value <= 0 disables caching entirely even if a flag asked for it."""
    raw = os.environ.get("RS_PIN_TTL")
    if raw is None:
        return DEFAULT_TTL_SECONDS
    try:
        return int(raw)
    except ValueError:
        return DEFAULT_TTL_SECONDS


def _machine_key() -> bytes:
    """A 32-byte key bound to this host+user. Not a secret store — its job is to
    make the cache file non-portable, not to resist a determined local attacker
    (who could re-derive it). Stable across reboots so the TTL is meaningful."""
    parts = [
        platform.node(),            # hostname
        platform.machine(),         # arch
        str(os.getuid()) if hasattr(os, "getuid") else os.environ.get("USERNAME", ""),
        # Stable per-install salt: the home dir path. Avoids volatile inputs
        # (PIDs, times) so the key is the same for every invocation.
        str(Path.home()),
    ]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).digest()


def store(cfg: Config, dek: bytes, *, ttl: int) -> None:
    """Cache ``dek`` until now+ttl. No-op if ttl <= 0."""
    if ttl <= 0:
        return
    from radiantshield_anonymiser.crypto import encrypt_phi

    ct, nonce = encrypt_phi(dek, _machine_key())
    doc = {
        "v": 1,
        "expires": int(time.time()) + ttl,
        "nonce": base64.b64encode(nonce).decode(),
        "dek": base64.b64encode(ct).decode(),
    }
    cfg.home.mkdir(parents=True, exist_ok=True)
    path = cfg.pin_cache_path
    # Write then chmod; best-effort tighten before content is sensitive-at-rest.
    path.write_text(json.dumps(doc), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    logger.debug("PIN cache written (ttl=%ss) → %s", ttl, path)


def load(cfg: Config) -> bytes | None:
    """Return the cached DEK if present and unexpired, else None (wiping a stale
    or unreadable cache as a side effect)."""
    path = cfg.pin_cache_path
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if int(doc.get("expires", 0)) <= int(time.time()):
            clear(cfg)
            return None
        from radiantshield_anonymiser.crypto import decrypt_phi

        nonce = base64.b64decode(doc["nonce"])
        ct = base64.b64decode(doc["dek"])
        dek = decrypt_phi(ct, nonce, _machine_key())
        if len(dek) != 32:
            clear(cfg)
            return None
        return dek
    except Exception:  # noqa: BLE001 — corrupt/foreign/tampered cache ⇒ ignore + wipe
        logger.debug("PIN cache unreadable — wiping", exc_info=True)
        clear(cfg)
        return None


def clear(cfg: Config) -> bool:
    """Remove the cache file. Returns True if a file was removed."""
    path = cfg.pin_cache_path
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        logger.debug("could not remove PIN cache %s", path, exc_info=True)
        return False
