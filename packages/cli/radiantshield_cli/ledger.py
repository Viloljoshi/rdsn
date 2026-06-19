"""Local encrypted PHI ledger (edge replacement for the platform secure_ledger).

A single SQLite file at ``~/.radiantshield/ledger.db`` holding one row per study:
the alias_id and the AES-256-GCM-encrypted PHI map (PatientName/ID,
AccessionNumber, the original StudyInstanceUID — everything needed to
re-identify). The schema mirrors the platform's ``alias_mappings`` table so the
re-identification path is identical, but **the data never leaves the edge box**.

Crypto and (de)serialisation are reused verbatim from
``radiantshield_anonymiser.crypto`` — the same AES-256-GCM the platform used. The
key comes from :mod:`keystore` (edge-generated, OS keystore / 0600 file).

Concurrency: a fresh short-lived ``sqlite3`` connection per operation, so the
agent's worker threads never share a connection. SQLite's file locking
serialises the (rare, one-per-study) writes.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from radiantshield_anonymiser.crypto import decrypt_phi, encrypt_phi

from . import keystore
from .config import Config


@dataclass(slots=True)
class LedgerRow:
    """One decrypted ledger entry — the original PHI for an anonymised study."""

    alias_id: str
    alias_study_uid: str | None
    created_at: str
    phi: dict | None  # None ⇒ row could not be decrypted (wrong/rotated key)

    @property
    def readable(self) -> bool:
        return self.phi is not None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS alias_mappings (
    alias_id        TEXT PRIMARY KEY,
    org_id          TEXT NOT NULL,
    alias_study_uid TEXT,
    encrypted_phi   BLOB NOT NULL,
    nonce           BLOB NOT NULL,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS alias_mappings_study_uid_idx
    ON alias_mappings (org_id, alias_study_uid);
"""


class LedgerNotFound(KeyError):
    """Raised when an alias_id is not present in the local ledger."""


class Ledger:
    def __init__(self, db_path: Path, key: bytes) -> None:
        self.db_path = db_path
        self._key = key
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA)  # multi-statement (table + index)
            conn.commit()
        # Lock the DB to owner-only (0600). It holds AES-GCM ciphertext, but
        # defence-in-depth: no other local user should even read the ledger.
        try:
            self.db_path.chmod(0o600)
        except OSError:
            pass

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path), timeout=30)

    # ── write ─────────────────────────────────────────────────────────────────
    def store(self, alias_id: str, org_id: str, phi: dict, alias_study_uid: str | None = None) -> None:
        """Encrypt + persist a PHI map. Idempotent (INSERT OR IGNORE), mirroring
        the platform's ``ON CONFLICT (alias_id) DO NOTHING``.

        ``alias_study_uid`` (the anonymised StudyInstanceUID) is indexed so AI
        results — which return carrying that UID — can be re-identified.
        """
        plaintext = json.dumps(phi, ensure_ascii=False).encode("utf-8")
        ciphertext, nonce = encrypt_phi(plaintext, self._key)
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO alias_mappings "
                "(alias_id, org_id, alias_study_uid, encrypted_phi, nonce, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (alias_id, org_id, alias_study_uid, ciphertext, nonce,
                 datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()

    # ── read ──────────────────────────────────────────────────────────────────
    def _decrypt_row(self, row) -> dict:
        plaintext = decrypt_phi(bytes(row[0]), bytes(row[1]), self._key)
        return json.loads(plaintext.decode("utf-8"))

    def lookup(self, org_id: str, alias_id: str) -> dict:
        """Decrypt + return the PHI map by alias_id.

        Raises:
            LedgerNotFound: if the alias is unknown for this org.
            cryptography.exceptions.InvalidTag: on tamper / wrong key (not caught).
        """
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT encrypted_phi, nonce FROM alias_mappings WHERE alias_id = ? AND org_id = ?",
                (alias_id, org_id),
            ).fetchone()
        if row is None:
            raise LedgerNotFound(f"alias_id {alias_id!r} not found in local ledger")
        return self._decrypt_row(row)

    def lookup_by_study_uid(self, org_id: str, alias_study_uid: str) -> dict:
        """Decrypt + return the PHI map by the anonymised StudyInstanceUID.

        This is how a returning AI result (which carries ``alias_study_uid`` as
        its StudyInstanceUID) is mapped back to the original patient for re-id.
        """
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT encrypted_phi, nonce FROM alias_mappings "
                "WHERE alias_study_uid = ? AND org_id = ?",
                (alias_study_uid, org_id),
            ).fetchone()
        if row is None:
            raise LedgerNotFound(f"alias_study_uid {alias_study_uid!r} not found in local ledger")
        return self._decrypt_row(row)

    def alias_id_by_study_uid(self, org_id: str, alias_study_uid: str) -> str:
        """Return the public ``alias_id`` for an anonymised StudyInstanceUID.

        Used when relaying AI results back: the result carries ``alias_study_uid``
        but the dashboard status events are keyed by ``alias_id`` (no PHI either).
        """
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT alias_id FROM alias_mappings "
                "WHERE alias_study_uid = ? AND org_id = ?",
                (alias_study_uid, org_id),
            ).fetchone()
        if row is None:
            raise LedgerNotFound(f"alias_study_uid {alias_study_uid!r} not found in local ledger")
        return str(row[0])

    def count(self) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM alias_mappings").fetchone()[0])

    # ── viewer queries (rshield ledger ...) ─────────────────────────────────────
    _SELECT = (
        "SELECT alias_id, alias_study_uid, created_at, encrypted_phi, nonce "
        "FROM alias_mappings"
    )

    def _to_row(self, r) -> LedgerRow:
        try:
            phi = json.loads(decrypt_phi(bytes(r[3]), bytes(r[4]), self._key).decode("utf-8"))
        except Exception:  # noqa: BLE001 — undecryptable (wrong/rotated key); keep the row visible
            phi = None
        return LedgerRow(alias_id=r[0], alias_study_uid=r[1], created_at=r[2], phi=phi)

    def recent(self, limit: int = 20, offset: int = 0) -> list[LedgerRow]:
        """Most-recent studies first (decrypted). Cheap — only ``limit`` rows decrypt."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"{self._SELECT} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [self._to_row(r) for r in rows]

    def iter_all(self) -> Iterator[LedgerRow]:
        """Stream every study (newest first), decrypting lazily — for search/browse."""
        with closing(self._connect()) as conn:
            for r in conn.execute(f"{self._SELECT} ORDER BY created_at DESC"):
                yield self._to_row(r)

    def get_by_prefix(self, alias_prefix: str) -> LedgerRow | None:
        """Resolve a study by full alias_id or a unique prefix (e.g. the 8-char short id)."""
        with closing(self._connect()) as conn:
            row = conn.execute(f"{self._SELECT} WHERE alias_id = ?", (alias_prefix,)).fetchone()
            if row is None:
                matches = conn.execute(
                    f"{self._SELECT} WHERE alias_id LIKE ? LIMIT 2", (alias_prefix + "%",)
                ).fetchall()
                if len(matches) > 1:
                    raise ValueError(f"prefix {alias_prefix!r} is ambiguous — matches multiple studies")
                row = matches[0] if matches else None
        return self._to_row(row) if row else None


def open_ledger(cfg: Config, *, remember_ttl: int | None = None) -> Ledger:
    """Open (or create) the edge ledger using the edge-generated key.

    ``remember_ttl`` (seconds) drives the short-lived PIN cache so the next few
    ``rshield`` commands skip the prompt; see :mod:`pin_cache`.
    """
    return Ledger(cfg.ledger_path, keystore.load_or_create_key(cfg, remember_ttl=remember_ttl))
