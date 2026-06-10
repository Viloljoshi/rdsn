"""Tests for edge_agent.vault — local encrypted PHI store."""

import sqlite3

import pytest
from cryptography.exceptions import InvalidTag

from edge_agent import keymgr
from edge_agent.vault import EdgeVault

_PHI = {"PatientName": "Doe^Jane", "PatientID": "MRN-12345", "StudyInstanceUID": "1.2.3.4.5"}


def _vault(tmp_path, master=None):
    master = master or keymgr.generate_master_key()
    return EdgeVault(str(tmp_path / "vault.db"), master), master


def test_store_and_lookup_roundtrip(tmp_path):
    vault, _ = _vault(tmp_path)
    vault.store("alias-1", "demo-org", _PHI)
    assert vault.lookup("demo-org", "alias-1") == _PHI


def test_real_study_uid_only_in_vault_not_plaintext(tmp_path):
    vault, _ = _vault(tmp_path)
    vault.store("alias-1", "demo-org", _PHI)
    # The raw ciphertext row must not contain the plaintext UID.
    conn = sqlite3.connect(str(tmp_path / "vault.db"))
    raw = conn.execute("SELECT encrypted_phi FROM alias_mappings WHERE alias_id='alias-1'").fetchone()[0]
    conn.close()
    assert b"1.2.3.4.5" not in bytes(raw)
    assert b"Doe^Jane" not in bytes(raw)


def test_distinct_records_use_distinct_keys(tmp_path):
    """Two records encrypt under different derived keys (per-record HKDF)."""
    vault, master = _vault(tmp_path)
    vault.store("alias-1", "demo-org", {"PatientID": "A"})
    vault.store("alias-2", "demo-org", {"PatientID": "A"})  # same plaintext
    conn = sqlite3.connect(str(tmp_path / "vault.db"))
    rows = dict(conn.execute("SELECT alias_id, encrypted_phi FROM alias_mappings").fetchall())
    conn.close()
    # identical plaintext under different per-record keys → different ciphertext
    assert bytes(rows["alias-1"]) != bytes(rows["alias-2"])


def test_idempotent_store(tmp_path):
    vault, _ = _vault(tmp_path)
    vault.store("alias-1", "demo-org", _PHI)
    vault.store("alias-1", "demo-org", {"PatientName": "Different"})  # ignored
    assert vault.lookup("demo-org", "alias-1") == _PHI


def test_cross_org_lookup_returns_none(tmp_path):
    vault, _ = _vault(tmp_path)
    vault.store("alias-1", "demo-org", _PHI)
    assert vault.lookup("other-org", "alias-1") is None


def test_missing_alias_returns_none(tmp_path):
    vault, _ = _vault(tmp_path)
    assert vault.lookup("demo-org", "nope") is None


def test_wrong_master_key_raises_invalid_tag(tmp_path):
    """A vault opened with a different master key must not silently mis-decrypt."""
    master = keymgr.generate_master_key()
    vault = EdgeVault(str(tmp_path / "vault.db"), master)
    vault.store("alias-1", "demo-org", _PHI)
    wrong = EdgeVault(str(tmp_path / "vault.db"), keymgr.generate_master_key())
    with pytest.raises(InvalidTag):
        wrong.lookup("demo-org", "alias-1")
