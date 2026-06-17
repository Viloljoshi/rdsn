"""Edge PHI-ledger key management.

The AES-256 key that protects the local PHI vault is **generated at the edge on
first run and never leaves the box** (never in the downloaded package, never on
the platform). Resolution order:

1. ``RS_LEDGER_KEY`` env var (base64, 32 bytes) — explicit provisioning / tests.
2. OS keystore via ``keyring`` (macOS Keychain / Windows DPAPI / Linux Secret
   Service) — preferred when available.
3. A ``0600`` key file under ``~/.radiantshield/ledger.key`` — fallback for
   headless boxes with no Secret Service.

On a fresh box none of these exist, so a random 32-byte key is generated and
persisted to the best available location (keyring, else the key file).

⚠ The key lives only here. Losing it means in-flight AI results can't be
re-identified (the original study still exists in the PACS). An optional
operator-controlled backup is recommended.
"""

from __future__ import annotations

import base64
import getpass
import json
import logging
import os
import sys

from .config import Config

logger = logging.getLogger(__name__)

_KEYRING_SERVICE = "radiantshield-edge"

# keyring is optional at runtime: import defensively so a missing/!functional
# backend (common on headless Linux) silently falls back to the key file.
try:
    import keyring as _keyring
except Exception:  # noqa: BLE001  pragma: no cover
    _keyring = None  # type: ignore[assignment]


class KeyError_(RuntimeError):
    """Raised when a configured key is present but malformed."""


class PassphraseError(KeyError_):
    """Raised when the ledger passphrase is missing, mismatched, or wrong."""


# ── Passphrase-wrapped key (envelope encryption; Option B) ────────────────────
# When ``cfg.ledger_passphrase_required`` is set, the random 32-byte data key is
# generated at the edge and stored ONLY as ciphertext, wrapped by a key derived
# from the operator's passphrase (scrypt). Nothing decrypts the ledger without the
# passphrase — not the agent, not `ledger`, not someone who copies the box's files.
_SCRYPT_N = 2 ** 15  # ~32 MB, tens of ms — tuned for an interactive unlock
_SCRYPT_R = 8
_SCRYPT_P = 1
# The ledger passphrase is a numeric PIN: digits only, at least this many.
_MIN_PIN_LEN = 4


def _validate_pin(pin: str) -> None:
    """The ledger PIN must be digits only and at least _MIN_PIN_LEN long."""
    if not pin.isdigit():
        raise PassphraseError("ledger PIN must be numbers only")
    if len(pin) < _MIN_PIN_LEN:
        raise PassphraseError(f"ledger PIN must be at least {_MIN_PIN_LEN} digits")


def _derive_kek(passphrase: str, salt: bytes) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    kdf = Scrypt(salt=salt, length=32, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    return kdf.derive(passphrase.encode("utf-8"))


_CREATE_BANNER = (
    "\n"
    "──────────────────────────────────────────────────────────────────────\n"
    "  Set a PIN for the LOCAL PHI LEDGER\n"
    "──────────────────────────────────────────────────────────────────────\n"
    "  This edge requires a PIN to open its PHI ledger — the\n"
    "  original ↔ alias re-identification history used to view & recover\n"
    "  patient identities.\n\n"
    "  • You are SETTING it now, on this box. It never leaves here and is\n"
    "    NOT recoverable — if you lose it, the ledger can't be opened.\n"
    "  • The agent and `rshield ledger` will ask for it from now on.\n"
    f"  • Numbers only — a PIN of at least {_MIN_PIN_LEN} digits.\n"
    "──────────────────────────────────────────────────────────────────────\n"
)


def _resolve_passphrase(*, confirm: bool) -> str:
    """RS_LEDGER_PASSPHRASE env (unattended; weaker) → interactive getpass prompt.

    ``confirm=True`` is the first-run *create* flow (with a clear banner +
    confirmation); ``confirm=False`` is the *unlock* flow on later runs.
    """
    env = os.environ.get("RS_LEDGER_PASSPHRASE")
    if env:
        return env
    if not sys.stdin.isatty():
        raise PassphraseError(
            "ledger passphrase required but no terminal is attached — set "
            "RS_LEDGER_PASSPHRASE or run the command interactively."
        )

    if confirm:
        print(_CREATE_BANNER, file=sys.stderr)
        pw = getpass.getpass(f"Create ledger PIN (numbers only, min {_MIN_PIN_LEN} digits): ")
        _validate_pin(pw)
        if pw != getpass.getpass("Confirm ledger PIN: "):
            raise PassphraseError("PINs do not match")
        print("✓ Ledger PIN set — keep it safe; it cannot be recovered.\n", file=sys.stderr)
        return pw

    return getpass.getpass("Ledger PIN (to open the PHI ledger): ")


def _wrap_dek(cfg: Config, dek: bytes, passphrase: str) -> None:
    from radiantshield_anonymiser.crypto import encrypt_phi

    salt = os.urandom(16)
    kek = _derive_kek(passphrase, salt)
    wrapped, nonce = encrypt_phi(dek, kek)  # AES-256-GCM wrap of the data key
    doc = {
        "v": 1, "kdf": "scrypt", "n": _SCRYPT_N, "r": _SCRYPT_R, "p": _SCRYPT_P,
        "salt": base64.b64encode(salt).decode(),
        "nonce": base64.b64encode(nonce).decode(),
        "wrapped": base64.b64encode(wrapped).decode(),
    }
    cfg.home.mkdir(parents=True, exist_ok=True)
    path = cfg.ledger_keywrap_path
    path.write_text(json.dumps(doc), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    logger.info("Ledger key wrapped with operator passphrase → %s (mode 0600)", path)


def _unwrap_dek(cfg: Config, passphrase: str) -> bytes:
    from radiantshield_anonymiser.crypto import decrypt_phi

    doc = json.loads(cfg.ledger_keywrap_path.read_text(encoding="utf-8"))
    salt = base64.b64decode(doc["salt"])
    nonce = base64.b64decode(doc["nonce"])
    wrapped = base64.b64decode(doc["wrapped"])
    kek = _derive_kek(passphrase, salt)
    try:
        return decrypt_phi(wrapped, nonce, kek)
    except Exception as exc:  # noqa: BLE001 — InvalidTag ⇒ wrong passphrase
        raise PassphraseError("wrong ledger passphrase") from exc


def _account(cfg: Config) -> str:
    return f"ledger-key-{cfg.org_id}"


def _decode(value: str) -> bytes:
    key = base64.b64decode(value, validate=True)
    if len(key) != 32:
        raise KeyError_(f"Ledger key must decode to 32 bytes, got {len(key)}")
    return key


def _from_env() -> bytes | None:
    val = os.environ.get("RS_LEDGER_KEY")
    return _decode(val) if val else None


def _from_keyring(cfg: Config) -> bytes | None:
    if _keyring is None:
        return None
    try:
        val = _keyring.get_password(_KEYRING_SERVICE, _account(cfg))
    except Exception:  # noqa: BLE001 — backend unavailable/locked
        logger.debug("keyring unavailable — falling back to key file", exc_info=True)
        return None
    return _decode(val) if val else None


def _from_file(cfg: Config) -> bytes | None:
    path = cfg.ledger_key_path
    if not path.is_file():
        return None
    return _decode(path.read_text(encoding="utf-8").strip())


def _persist(cfg: Config, key: bytes) -> None:
    encoded = base64.b64encode(key).decode()
    if _keyring is not None:
        try:
            _keyring.set_password(_KEYRING_SERVICE, _account(cfg), encoded)
            logger.info("Ledger key stored in OS keystore (%s)", _KEYRING_SERVICE)
            return
        except Exception:  # noqa: BLE001
            logger.debug("keyring set failed — writing key file", exc_info=True)
    cfg.home.mkdir(parents=True, exist_ok=True)
    path = cfg.ledger_key_path
    path.write_text(encoded, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    logger.info("Ledger key stored in key file %s (mode 0600)", path)


def load_or_create_key(cfg: Config, *, remember_ttl: int | None = None) -> bytes:
    """Return the edge's 32-byte ledger key, generating + persisting on first run.

    With ``ledger_passphrase_required`` (Option B) the key is wrapped by a
    passphrase-derived KEK; only the operator's passphrase can unlock it. The env
    keystore/file path is NOT consulted in this mode (it would be a bypass).

    ``remember_ttl`` (seconds) caches the unwrapped key for that long so
    subsequent ``rshield`` invocations skip the prompt (on by default — callers
    pass ``pin_cache.ttl_seconds()``; ``RS_PIN_TTL=0`` ⇒ ``0`` disables it). A
    falsy value reuses an existing valid cache but doesn't refresh it. See
    :mod:`pin_cache`.
    """
    if getattr(cfg, "ledger_passphrase_required", False):
        if cfg.ledger_keywrap_path.is_file():
            from . import pin_cache

            cached = pin_cache.load(cfg)
            if cached is not None:
                return cached
            dek = _unwrap_dek(cfg, _resolve_passphrase(confirm=False))
            if remember_ttl:
                pin_cache.store(cfg, dek, ttl=remember_ttl)
            return dek
        # First run on a passphrase-protected edge: mint a key + set a passphrase.
        dek = os.urandom(32)
        _wrap_dek(cfg, dek, _resolve_passphrase(confirm=True))
        if remember_ttl:
            from . import pin_cache

            pin_cache.store(cfg, dek, ttl=remember_ttl)
        return dek

    key = _from_env() or _from_keyring(cfg) or _from_file(cfg)
    if key is not None:
        return key
    key = os.urandom(32)
    _persist(cfg, key)
    return key


def key_location(cfg: Config) -> str:
    """Human-readable description of where the key currently lives (for `doctor`)."""
    if getattr(cfg, "ledger_passphrase_required", False):
        return (
            "passphrase-wrapped (envelope)"
            if cfg.ledger_keywrap_path.is_file()
            else "passphrase required (not set yet)"
        )
    if os.environ.get("RS_LEDGER_KEY"):
        return "env (RS_LEDGER_KEY)"
    if _from_keyring(cfg) is not None:
        return f"OS keystore ({_KEYRING_SERVICE})"
    if cfg.ledger_key_path.is_file():
        return f"key file {cfg.ledger_key_path}"
    return "not yet created"
