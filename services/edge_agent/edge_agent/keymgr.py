"""Edge vault key management.

The edge holds a single per-edge **master key** (AES-256). PHI records are NOT
encrypted directly under it — instead each record gets its own key derived via
HKDF(master_key, salt=alias_id). Per-record keys mean each AES-GCM key encrypts
exactly once, so the random-nonce collision risk that matters at bulk volume is
eliminated (each (key, nonce) pair is unique by construction).

The master key:
  - is generated at enrollment and NEVER transmitted to central,
  - is stored on the edge host with restrictive permissions (0600), separate
    from the vault DB file,
  - can be exported as a passphrase-wrapped blob for client-side backup
    (the only thing standing between a host failure and permanent PHI loss).
"""

import base64
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

_RECORD_KEY_INFO = b"radiantshield-edge-vault-record-v1"
_SCRYPT_N = 2 ** 15
_SCRYPT_R = 8
_SCRYPT_P = 1


def generate_master_key() -> bytes:
    """Return a fresh 32-byte master key."""
    return os.urandom(32)


def derive_record_key(master_key: bytes, alias_id: str) -> bytes:
    """Derive a per-record 32-byte key from the master key, salted by alias_id.

    Distinct alias_id → distinct key, so each key is used for exactly one record.
    """
    if len(master_key) != 32:
        raise ValueError(f"master key must be 32 bytes, got {len(master_key)}")
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=alias_id.encode("utf-8"),
        info=_RECORD_KEY_INFO,
    )
    return hkdf.derive(master_key)


def hmac_study_key(master_key: bytes, study_instance_uid: str) -> str:
    """Return a non-reversible keyed digest of a real StudyInstanceUID.

    Used as the edge state dedup key. A bare SHA-256 of a UID is dictionary-
    reversible; keying it with a master-derived secret makes the stored value
    useless to anyone without the key, while remaining stable for dedup.
    """
    derived = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"radiantshield-edge-study-key-v1",
        info=study_instance_uid.encode("utf-8"),
    ).derive(master_key)
    return base64.urlsafe_b64encode(derived).decode("ascii").rstrip("=")


# ── Master key load / persist ─────────────────────────────────────────────────


def load_master_key(*, inline_b64: str = "", key_path: str = "") -> bytes:
    """Load the master key from an inline base64 string or a key file.

    Inline takes precedence (dev/tests). Raises if neither yields a 32-byte key.
    """
    if inline_b64:
        key = base64.b64decode(inline_b64, validate=True)
    elif key_path and os.path.exists(key_path):
        with open(key_path, "rb") as fh:
            raw = fh.read().strip()
        # Accept either raw 32 bytes or base64-encoded 32 bytes.
        key = raw if len(raw) == 32 else base64.b64decode(raw, validate=True)
    else:
        raise FileNotFoundError(
            "No edge master key available — set EDGE_MASTER_KEY or run enrollment "
            "to generate one at EDGE_KEY_PATH."
        )
    if len(key) != 32:
        raise ValueError(f"edge master key must be 32 bytes, got {len(key)}")
    return key


def save_master_key(key_path: str, key: bytes, *, overwrite: bool = False) -> None:
    """Persist the master key to ``key_path`` with 0600 permissions.

    Refuses to overwrite an existing key unless ``overwrite=True`` — overwriting a
    live key would orphan every vaulted PHI record (a PHI-loss footgun). The
    installer must always call with overwrite=False.
    """
    if len(key) != 32:
        raise ValueError(f"edge master key must be 32 bytes, got {len(key)}")
    if os.path.exists(key_path) and not overwrite:
        raise FileExistsError(
            f"refusing to overwrite existing edge master key at {key_path} — "
            "overwriting orphans all vaulted PHI"
        )
    # Create with restrictive perms from the start (avoid a window at default umask).
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, base64.b64encode(key))
    finally:
        os.close(fd)
    os.chmod(key_path, 0o600)


# ── Wrapped export for client-side backup ──────────────────────────────────────


def wrap_key(master_key: bytes, passphrase: str) -> str:
    """Return a passphrase-sealed, base64 export blob of the master key.

    Format (after base64-decode): salt(16) || nonce(12) || ciphertext. The client
    stores this in their own secrets manager; central never sees it.
    """
    if len(master_key) != 32:
        raise ValueError(f"master key must be 32 bytes, got {len(master_key)}")
    salt = os.urandom(16)
    wrapping_key = Scrypt(salt=salt, length=32, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P).derive(
        passphrase.encode("utf-8")
    )
    nonce = os.urandom(12)
    ciphertext = AESGCM(wrapping_key).encrypt(nonce, master_key, None)
    return base64.b64encode(salt + nonce + ciphertext).decode("ascii")


def unwrap_key(blob_b64: str, passphrase: str) -> bytes:
    """Recover the master key from a wrap_key() export. Raises InvalidTag on bad passphrase."""
    blob = base64.b64decode(blob_b64, validate=True)
    salt, nonce, ciphertext = blob[:16], blob[16:28], blob[28:]
    wrapping_key = Scrypt(salt=salt, length=32, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P).derive(
        passphrase.encode("utf-8")
    )
    return AESGCM(wrapping_key).decrypt(nonce, ciphertext, None)
