"""Edge PHI ledger (SQLite + AES) + keystore key management."""

import base64

import pytest

from radiantshield_cli import keystore, ledger
from radiantshield_cli.config import load_config

_PHI = {"PatientName": "Doe^John", "PatientID": "MRN-001", "StudyInstanceUID": "1.2.3"}


def _key_env(monkeypatch):
    monkeypatch.setenv("RS_LEDGER_KEY", base64.b64encode(b"k" * 32).decode())


# ── keystore ──────────────────────────────────────────────────────────────────

def test_key_from_env(rs_home, monkeypatch):
    _key_env(monkeypatch)
    cfg = load_config()
    assert keystore.load_or_create_key(cfg) == b"k" * 32


def test_key_generated_and_persisted_to_file(rs_home, monkeypatch):
    # No env key; force the file fallback by disabling keyring.
    monkeypatch.delenv("RS_LEDGER_KEY", raising=False)
    monkeypatch.setattr(keystore, "_keyring", None)
    cfg = load_config()
    k1 = keystore.load_or_create_key(cfg)
    assert len(k1) == 32
    assert cfg.ledger_key_path.is_file()
    # mode 0600
    assert (cfg.ledger_key_path.stat().st_mode & 0o777) == 0o600
    # second call returns the SAME persisted key (no regeneration)
    assert keystore.load_or_create_key(cfg) == k1


def test_key_rejects_bad_length(rs_home, monkeypatch):
    monkeypatch.setenv("RS_LEDGER_KEY", base64.b64encode(b"short").decode())
    with pytest.raises(keystore.KeyError_):
        keystore.load_or_create_key(load_config())


# ── ledger ────────────────────────────────────────────────────────────────────

def test_store_and_lookup_round_trip(rs_home, monkeypatch):
    _key_env(monkeypatch)
    led = ledger.open_ledger(load_config())
    led.store("alias-1", "demo-org", _PHI)
    assert led.lookup("demo-org", "alias-1") == _PHI
    assert led.count() == 1


def test_lookup_missing_raises(rs_home, monkeypatch):
    _key_env(monkeypatch)
    led = ledger.open_ledger(load_config())
    with pytest.raises(ledger.LedgerNotFound):
        led.lookup("demo-org", "nope")


def test_store_is_idempotent(rs_home, monkeypatch):
    _key_env(monkeypatch)
    led = ledger.open_ledger(load_config())
    led.store("alias-1", "demo-org", _PHI)
    led.store("alias-1", "demo-org", {"PatientName": "Changed^Name"})  # ignored
    assert led.lookup("demo-org", "alias-1") == _PHI  # original preserved
    assert led.count() == 1


def test_org_scoping(rs_home, monkeypatch):
    _key_env(monkeypatch)
    led = ledger.open_ledger(load_config())
    led.store("alias-x", "demo-org", _PHI)
    with pytest.raises(ledger.LedgerNotFound):
        led.lookup("other-org", "alias-x")  # wrong org → not found


def test_persists_across_reopen(rs_home, monkeypatch):
    _key_env(monkeypatch)
    cfg = load_config()
    ledger.open_ledger(cfg).store("alias-1", "demo-org", _PHI)
    # reopen a fresh Ledger against the same db file + key
    assert ledger.open_ledger(cfg).lookup("demo-org", "alias-1") == _PHI


def test_tamper_detection(rs_home, monkeypatch):
    from cryptography.exceptions import InvalidTag

    _key_env(monkeypatch)
    cfg = load_config()
    led = ledger.open_ledger(cfg)
    led.store("alias-1", "demo-org", _PHI)
    # Corrupt the ciphertext directly in SQLite.
    import sqlite3

    with sqlite3.connect(str(cfg.ledger_path)) as conn:
        conn.execute("UPDATE alias_mappings SET encrypted_phi = ? WHERE alias_id = ?",
                     (b"corrupted-bytes", "alias-1"))
        conn.commit()
    with pytest.raises(InvalidTag):
        led.lookup("demo-org", "alias-1")
