"""Tests for the short-lived PIN cache (sudo-style key reuse, on by default)."""

import json
import stat
import time


from radiantshield_cli import keystore, pin_cache
from radiantshield_cli.config import Config


def _cfg(tmp_path):
    return Config(home=tmp_path, ledger_passphrase_required=True)


def test_store_then_load_roundtrip(tmp_path):
    cfg = _cfg(tmp_path)
    dek = b"k" * 32
    pin_cache.store(cfg, dek, ttl=300)
    assert pin_cache.load(cfg) == dek


def test_cache_file_is_0600_and_holds_no_plaintext_key(tmp_path):
    cfg = _cfg(tmp_path)
    dek = b"s" * 32
    pin_cache.store(cfg, dek, ttl=300)
    path = cfg.pin_cache_path
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    doc = json.loads(path.read_text())
    # The stored DEK is ciphertext, not the raw key.
    import base64

    assert base64.b64decode(doc["dek"]) != dek


def test_expired_cache_is_ignored_and_wiped(tmp_path):
    cfg = _cfg(tmp_path)
    pin_cache.store(cfg, b"x" * 32, ttl=300)
    # Rewrite with an expiry in the past.
    doc = json.loads(cfg.pin_cache_path.read_text())
    doc["expires"] = int(time.time()) - 1
    cfg.pin_cache_path.write_text(json.dumps(doc))
    assert pin_cache.load(cfg) is None
    assert not cfg.pin_cache_path.is_file()  # wiped as a side effect


def test_ttl_zero_does_not_write(tmp_path):
    cfg = _cfg(tmp_path)
    pin_cache.store(cfg, b"y" * 32, ttl=0)
    assert not cfg.pin_cache_path.is_file()


def test_clear_removes_cache(tmp_path):
    cfg = _cfg(tmp_path)
    pin_cache.store(cfg, b"z" * 32, ttl=300)
    assert pin_cache.clear(cfg) is True
    assert pin_cache.load(cfg) is None
    assert pin_cache.clear(cfg) is False  # already gone


def test_tampered_cache_is_rejected(tmp_path):
    cfg = _cfg(tmp_path)
    pin_cache.store(cfg, b"a" * 32, ttl=300)
    doc = json.loads(cfg.pin_cache_path.read_text())
    doc["dek"] = doc["dek"][:-4] + "AAAA"  # corrupt ciphertext
    cfg.pin_cache_path.write_text(json.dumps(doc))
    assert pin_cache.load(cfg) is None  # decrypt fails ⇒ None + wipe


def test_ttl_seconds_env_override(tmp_path, monkeypatch):
    monkeypatch.delenv("RS_PIN_TTL", raising=False)
    assert pin_cache.ttl_seconds() == pin_cache.DEFAULT_TTL_SECONDS
    monkeypatch.setenv("RS_PIN_TTL", "60")
    assert pin_cache.ttl_seconds() == 60
    monkeypatch.setenv("RS_PIN_TTL", "not-a-number")
    assert pin_cache.ttl_seconds() == pin_cache.DEFAULT_TTL_SECONDS


def test_second_unlock_uses_cache_not_prompt(tmp_path, monkeypatch):
    # First unlock prompts + caches; the second must NOT call getpass.
    monkeypatch.delenv("RS_LEDGER_PASSPHRASE", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    calls = {"n": 0}

    def fake_getpass(*a, **k):
        calls["n"] += 1
        return "4271"

    monkeypatch.setattr(keystore.getpass, "getpass", fake_getpass)
    cfg = _cfg(tmp_path)

    # Create the wrapped key (first run) + cache it.
    k1 = keystore.load_or_create_key(cfg, remember_ttl=300)
    prompts_after_create = calls["n"]

    # Subsequent open must hit the cache — no new prompt, same key.
    k2 = keystore.load_or_create_key(cfg)
    assert k2 == k1
    assert calls["n"] == prompts_after_create  # no additional getpass call


def test_falsy_ttl_still_consumes_existing_cache(tmp_path, monkeypatch):
    # A prior run cached the key; a later call that doesn't refresh (ttl falsy)
    # should still skip the prompt while the cache is valid.
    monkeypatch.delenv("RS_LEDGER_PASSPHRASE", raising=False)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(keystore.getpass, "getpass", lambda *a, **k: "4271")
    cfg = _cfg(tmp_path)
    k1 = keystore.load_or_create_key(cfg, remember_ttl=300)

    # Now make getpass explode — if the cache is honoured, it's never called.
    def boom(*a, **k):
        raise AssertionError("should not prompt — cache is valid")

    monkeypatch.setattr(keystore.getpass, "getpass", boom)
    assert keystore.load_or_create_key(cfg, remember_ttl=None) == k1
