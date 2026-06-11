"""Tests for the passphrase-wrapped ledger key (Option B — envelope encryption)."""

from __future__ import annotations

import base64
import json
import stat

import pytest

from radiantshield_cli import keystore
from radiantshield_cli.config import Config


def _cfg(tmp_path, *, passphrase=True):
    return Config(home=tmp_path, ledger_passphrase_required=passphrase)


def test_envelope_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("RS_LEDGER_PASSPHRASE", "correct horse battery staple")
    cfg = _cfg(tmp_path)
    k1 = keystore.load_or_create_key(cfg)          # first run: mint + wrap
    assert len(k1) == 32 and cfg.ledger_keywrap_path.is_file()
    k2 = keystore.load_or_create_key(cfg)          # reload: unwrap
    assert k1 == k2


def test_wrong_passphrase_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("RS_LEDGER_PASSPHRASE", "the-right-one-123")
    cfg = _cfg(tmp_path)
    keystore.load_or_create_key(cfg)
    monkeypatch.setenv("RS_LEDGER_PASSPHRASE", "the-wrong-one-123")
    with pytest.raises(keystore.PassphraseError):
        keystore.load_or_create_key(cfg)


def test_wrapped_file_holds_no_plaintext_key(tmp_path, monkeypatch):
    monkeypatch.setenv("RS_LEDGER_PASSPHRASE", "secret-passphrase-xyz")
    cfg = _cfg(tmp_path)
    key = keystore.load_or_create_key(cfg)
    doc = json.loads(cfg.ledger_keywrap_path.read_text())
    assert {"salt", "nonce", "wrapped"} <= set(doc)
    assert base64.b64decode(doc["wrapped"]) != key   # stored value is ciphertext, not the key


def test_keywrap_file_is_0600(tmp_path, monkeypatch):
    monkeypatch.setenv("RS_LEDGER_PASSPHRASE", "secret-passphrase-xyz")
    cfg = _cfg(tmp_path)
    keystore.load_or_create_key(cfg)
    assert stat.S_IMODE(cfg.ledger_keywrap_path.stat().st_mode) == 0o600


def test_no_passphrase_mode_skips_wrapping(tmp_path, monkeypatch):
    # Default mode (no passphrase): use RS_LEDGER_KEY env, no keywrap file created.
    monkeypatch.setenv("RS_LEDGER_KEY", base64.b64encode(b"x" * 32).decode())
    cfg = _cfg(tmp_path, passphrase=False)
    key = keystore.load_or_create_key(cfg)
    assert key == b"x" * 32
    assert not cfg.ledger_keywrap_path.is_file()


def test_short_pin_rejected_on_create(tmp_path, monkeypatch):
    # Interactive create enforces a numeric PIN of at least _MIN_PIN_LEN digits;
    # a 3-digit PIN is too short.
    monkeypatch.delenv("RS_LEDGER_PASSPHRASE", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(keystore.getpass, "getpass", lambda *a, **k: "123")
    cfg = _cfg(tmp_path)
    with pytest.raises(keystore.PassphraseError):
        keystore.load_or_create_key(cfg)


def test_non_numeric_pin_rejected_on_create(tmp_path, monkeypatch):
    # The PIN must be digits only — a long alphabetic passphrase is rejected.
    monkeypatch.delenv("RS_LEDGER_PASSPHRASE", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(keystore.getpass, "getpass", lambda *a, **k: "letters")
    cfg = _cfg(tmp_path)
    with pytest.raises(keystore.PassphraseError):
        keystore.load_or_create_key(cfg)


def test_numeric_pin_accepted_on_create(tmp_path, monkeypatch):
    # A 4-digit numeric PIN is accepted; both create prompts return the same value.
    monkeypatch.delenv("RS_LEDGER_PASSPHRASE", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(keystore.getpass, "getpass", lambda *a, **k: "4271")
    cfg = _cfg(tmp_path)
    key = keystore.load_or_create_key(cfg)
    assert len(key) == 32 and cfg.ledger_keywrap_path.is_file()
