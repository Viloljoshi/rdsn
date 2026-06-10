"""Tests for edge_agent.keymgr — per-record key derivation, study-key HMAC, wrapped export."""

import base64
import os

import pytest
from cryptography.exceptions import InvalidTag

from edge_agent import keymgr


def test_generate_master_key_is_32_bytes():
    assert len(keymgr.generate_master_key()) == 32


def test_derive_record_key_is_per_alias():
    master = keymgr.generate_master_key()
    k1 = keymgr.derive_record_key(master, "alias-1")
    k2 = keymgr.derive_record_key(master, "alias-2")
    assert len(k1) == 32 and len(k2) == 32
    assert k1 != k2  # distinct alias → distinct key (each key encrypts once)
    # deterministic for the same alias
    assert keymgr.derive_record_key(master, "alias-1") == k1


def test_study_key_is_keyed_and_non_reversible():
    master = keymgr.generate_master_key()
    other = keymgr.generate_master_key()
    uid = "1.2.840.113619.2.55.3.12345"
    sk = keymgr.hmac_study_key(master, uid)
    # stable for same (key, uid)
    assert keymgr.hmac_study_key(master, uid) == sk
    # different key → different study_key (not a bare digest of the UID)
    assert keymgr.hmac_study_key(other, uid) != sk
    # the raw UID does not appear in the key
    assert uid not in sk


def test_save_master_key_refuses_overwrite(tmp_path):
    key = keymgr.generate_master_key()
    path = str(tmp_path / "edge.key")
    keymgr.save_master_key(path, key)
    assert oct(os.stat(path).st_mode)[-3:] == "600"
    with pytest.raises(FileExistsError):
        keymgr.save_master_key(path, keymgr.generate_master_key())  # must not clobber


def test_load_master_key_inline_and_file(tmp_path):
    key = keymgr.generate_master_key()
    inline = base64.b64encode(key).decode()
    assert keymgr.load_master_key(inline_b64=inline) == key
    path = str(tmp_path / "edge.key")
    keymgr.save_master_key(path, key)
    assert keymgr.load_master_key(key_path=path) == key


def test_load_master_key_missing_raises():
    with pytest.raises(FileNotFoundError):
        keymgr.load_master_key()


def test_wrap_unwrap_roundtrip():
    key = keymgr.generate_master_key()
    blob = keymgr.wrap_key(key, "correct horse battery staple")
    assert keymgr.unwrap_key(blob, "correct horse battery staple") == key
    # the raw key is not recoverable from the blob without the passphrase
    assert base64.b64encode(key).decode() not in blob


def test_unwrap_with_wrong_passphrase_raises():
    blob = keymgr.wrap_key(keymgr.generate_master_key(), "right")
    with pytest.raises(InvalidTag):
        keymgr.unwrap_key(blob, "wrong")
