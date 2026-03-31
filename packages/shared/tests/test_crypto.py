"""Tests for AES-256-GCM encrypt/decrypt utilities."""

import os

import pytest
from cryptography.exceptions import InvalidTag

from shared.crypto import decrypt_phi, encrypt_phi


@pytest.fixture
def key() -> bytes:
    return os.urandom(32)


def test_round_trip(key):
    plaintext = b"patient_name=John Doe, dob=1980-01-01"
    ciphertext, nonce = encrypt_phi(plaintext, key)
    assert decrypt_phi(ciphertext, nonce, key) == plaintext


def test_round_trip_unicode(key):
    """Patient names with non-ASCII characters must survive encode/decode."""
    plaintext = "患者名=田中太郎, name=Müller".encode()
    ciphertext, nonce = encrypt_phi(plaintext, key)
    assert decrypt_phi(ciphertext, nonce, key) == plaintext


def test_ciphertext_differs_from_plaintext(key):
    plaintext = b"secret data"
    ciphertext, _ = encrypt_phi(plaintext, key)
    assert ciphertext != plaintext


def test_nonce_is_unique(key):
    """Each encrypt call must produce a distinct nonce."""
    _, nonce1 = encrypt_phi(b"data", key)
    _, nonce2 = encrypt_phi(b"data", key)
    assert nonce1 != nonce2


def test_nonce_length(key):
    _, nonce = encrypt_phi(b"data", key)
    assert len(nonce) == 12


def test_wrong_key_raises_invalid_tag(key):
    plaintext = b"secret"
    ciphertext, nonce = encrypt_phi(plaintext, key)
    wrong_key = os.urandom(32)
    with pytest.raises(InvalidTag):
        decrypt_phi(ciphertext, nonce, wrong_key)


def test_tampered_ciphertext_raises_invalid_tag(key):
    plaintext = b"secret"
    ciphertext, nonce = encrypt_phi(plaintext, key)
    tampered = bytes([ciphertext[0] ^ 0xFF]) + ciphertext[1:]
    with pytest.raises(InvalidTag):
        decrypt_phi(tampered, nonce, key)


def test_short_key_raises_value_error():
    with pytest.raises(ValueError, match="32-byte"):
        encrypt_phi(b"data", b"tooshort")


def test_short_key_decrypt_raises_value_error(key):
    ciphertext, nonce = encrypt_phi(b"data", key)
    with pytest.raises(ValueError, match="32-byte"):
        decrypt_phi(ciphertext, nonce, b"tooshort")
