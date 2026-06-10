"""Local encrypted PHI vault (edge-only).

A single SQLite file, separate from the job-state DB, holding PHI ciphertext keyed
by alias_id. Each record is encrypted under its own HKDF-derived key (keymgr), so
no key is ever reused for more than one record. The real StudyInstanceUID lives
inside the encrypted PHI payload (extract_phi captures it) — it is never stored in
plaintext and never leaves the edge.

Mirrors the central secure_ledger contract (store / lookup, idempotent, cross-org
isolation) but runs locally with the per-edge master key the client controls.
"""

import json
import sqlite3
from contextlib import closing

from shared.crypto import decrypt_phi, encrypt_phi

from .keymgr import derive_record_key

_SCHEMA = """
CREATE TABLE IF NOT EXISTS alias_mappings (
    alias_id      TEXT PRIMARY KEY,
    org_id        TEXT NOT NULL,
    encrypted_phi BLOB NOT NULL,
    nonce         BLOB NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


class EdgeVault:
    """Encrypted PHI store backed by a local SQLite file."""

    def __init__(self, db_path: str, master_key: bytes):
        if len(master_key) != 32:
            raise ValueError(f"master key must be 32 bytes, got {len(master_key)}")
        self._db_path = db_path
        self._master = master_key
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        # New connection per call — sqlite3 connections are not thread-safe.
        conn = sqlite3.connect(self._db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA)
            conn.commit()

    def store(self, alias_id: str, org_id: str, phi: dict) -> None:
        """Encrypt and store the PHI dict for alias_id. Idempotent (first write wins).

        The phi dict is exactly what shared.anonymise.extract_phi() returns —
        keyword→value strings, including the real StudyInstanceUID.
        """
        record_key = derive_record_key(self._master, alias_id)
        ciphertext, nonce = encrypt_phi(json.dumps(phi).encode("utf-8"), record_key)
        with closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT INTO alias_mappings (alias_id, org_id, encrypted_phi, nonce)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(alias_id) DO NOTHING
                """,
                (alias_id, org_id, ciphertext, nonce),
            )
            conn.commit()

    def lookup(self, org_id: str, alias_id: str) -> dict | None:
        """Return the decrypted PHI dict for alias_id, or None if absent / wrong org.

        Raises cryptography.exceptions.InvalidTag if the ciphertext is tampered or
        the master key is wrong — callers MUST NOT swallow it (it signals corruption
        or an attack, and means the result cannot be re-identified).
        """
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT org_id, encrypted_phi, nonce FROM alias_mappings WHERE alias_id = ?",
                (alias_id,),
            ).fetchone()
        if row is None:
            return None
        row_org, ciphertext, nonce = row
        if row_org != org_id:
            # Cross-org access — treat as not found (no leak across orgs).
            return None
        record_key = derive_record_key(self._master, alias_id)
        plaintext = decrypt_phi(bytes(ciphertext), bytes(nonce), record_key)
        return json.loads(plaintext)
