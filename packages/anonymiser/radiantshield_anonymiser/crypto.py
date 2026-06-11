"""AES-256-GCM encryption utilities for PHI at rest.

Usage:
    key = base64.b64decode(...)  # 32 bytes
    ciphertext, nonce = encrypt_phi(plaintext, key)
    plaintext = decrypt_phi(ciphertext, nonce, key)

Nonce: 12-byte random per encryption call (GCM standard), generated automatically.

Security note: AES-256-GCM nonces are 96-bit random values. Collision probability
becomes non-negligible at ~2^32 (~4 billion) encryptions per key. Production at
scale should use counter-based nonces or per-record HKDF.
"""

import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def encrypt_phi(plaintext: bytes, key: bytes) -> tuple[bytes, bytes]:
    """Encrypt plaintext with AES-256-GCM.

    Args:
        plaintext: Raw bytes to encrypt (e.g. JSON-encoded PHI dict).
        key: 32-byte AES key.

    Returns:
        (ciphertext, nonce) — both must be stored to enable decryption.

    Raises:
        ValueError: If key is not exactly 32 bytes.
    """
    if len(key) != 32:
        raise ValueError(f"AES-256-GCM requires a 32-byte key, got {len(key)} bytes")
    nonce = os.urandom(12)
    aesgcm = AESGCM(key)
    ciphertext = aesgcm.encrypt(nonce, plaintext, None)
    return ciphertext, nonce


def decrypt_phi(ciphertext: bytes, nonce: bytes, key: bytes) -> bytes:
    """Decrypt AES-256-GCM ciphertext.

    Args:
        ciphertext: Encrypted bytes including GCM authentication tag.
        nonce: 12-byte nonce used during encryption.
        key: 32-byte AES key.

    Returns:
        Decrypted plaintext bytes.

    Raises:
        ValueError: If key is not exactly 32 bytes.
        cryptography.exceptions.InvalidTag: If ciphertext is tampered or key is wrong.
            Callers must NOT catch this silently — it indicates corruption or attack.
    """
    if len(key) != 32:
        raise ValueError(f"AES-256-GCM requires a 32-byte key, got {len(key)} bytes")
    aesgcm = AESGCM(key)
    return aesgcm.decrypt(nonce, ciphertext, None)
