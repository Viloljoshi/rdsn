"""Durable edge job-state store (SQLite, separate file from the vault).

Tracks each study through the edge pipeline so a bulk run is crash-safe, resumable,
and idempotent. Key safety properties:

  * The dedup key is a KEYED HMAC of the real StudyInstanceUID (keymgr.hmac_study_key),
    not a bare digest — a raw UID hash is dictionary-reversible.
  * alias_id / alias_study_uid are allocated ONCE at registration and reused on
    resume — regenerating mid-study would create duplicate central studies or drop
    images.
  * Every status transition is a compare-and-swap (UPDATE ... WHERE study_key=? AND
    status=?) counting only rowcount==1 as success — prevents double-issue across the
    daemon's concurrent loops.
  * `failed` is terminal and is NOT recovered on startup (no poison re-queue loop).

The daemon owns this DB exclusively; the CLI reaches it over the control socket.
"""

import sqlite3
import uuid
from contextlib import closing

from pydicom.uid import generate_uid


# ── Edge-local pipeline states ────────────────────────────────────────────────
class EdgeStatus:
    PENDING = "pending"            # registered, not yet anonymised
    ANONYMISING = "anonymising"    # in-progress anonymise (recover → pending)
    ANONYMISED = "anonymised"      # vaulted + de-identified, ready to forward
    FORWARDING = "forwarding"      # in-progress forward to central (recover → anonymised)
    FORWARDED = "forwarded"        # accepted by central; awaiting AI result
    RESULT_PENDING = "result_pending"  # result available; in-progress deliver (recover → forwarded)
    DELIVERED = "delivered"        # re-identified + delivered to local PACS (terminal)
    FAILED = "failed"              # terminal, NOT recovered


# Crash recovery: in-progress states → the resumable state to reset them to.
# Re-running from these is safe (alias ids reused; central ingest is idempotent).
_RECOVERY = {
    EdgeStatus.ANONYMISING: EdgeStatus.PENDING,
    EdgeStatus.FORWARDING: EdgeStatus.ANONYMISED,
    EdgeStatus.RESULT_PENDING: EdgeStatus.FORWARDED,
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS edge_studies (
    study_key         TEXT PRIMARY KEY,
    alias_id          TEXT NOT NULL UNIQUE,
    alias_study_uid   TEXT NOT NULL UNIQUE,
    org_id            TEXT NOT NULL,
    status            TEXT NOT NULL,
    modality          TEXT,
    body_part         TEXT,
    study_description  TEXT,
    file_count        INTEGER NOT NULL DEFAULT 0,
    files_anonymised  INTEGER NOT NULL DEFAULT 0,
    error             TEXT,
    claimed_at        TEXT,
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at        TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_edge_studies_status ON edge_studies (status);

-- ── SCP push-ingest accumulation (TRANSIENT, pre-anonymisation) ──────────────
-- Tracks instances arriving via the C-STORE SCP, keyed by the real
-- StudyInstanceUID, BEFORE they enter the anonymise pipeline. Unlike
-- edge_studies (the durable, PHI-free job record), a row here is ephemeral:
-- it exists only while a study is being received + staged on disk, and is
-- DELETED once the study is claimed and handed to the Ingestor. The matching
-- bytes live in the SCP incoming dir. last_received_at is reset on EVERY
-- instance so the idle clock spans associations; the central completion-timer
-- pattern, on local SQLite instead of Postgres.
CREATE TABLE IF NOT EXISTS scp_incoming (
    study_uid          TEXT PRIMARY KEY,
    status             TEXT NOT NULL DEFAULT 'receiving',  -- 'receiving' | 'claimed'
    instance_count     INTEGER NOT NULL DEFAULT 0,
    total_bytes        INTEGER NOT NULL DEFAULT 0,
    modality           TEXT,                               -- first-instance-wins
    body_part          TEXT,
    first_received_at  TEXT NOT NULL DEFAULT (datetime('now')),
    last_received_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_scp_incoming_status ON scp_incoming (status);
"""


class EdgeState:
    def __init__(self, db_path: str):
        self._db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA)
            conn.commit()

    # ── Registration (allocate-once) ─────────────────────────────────────────
    def register_study(
        self,
        study_key: str,
        org_id: str,
        *,
        modality: str | None = None,
        body_part: str | None = None,
        study_description: str | None = None,
    ) -> dict:
        """Register a study for processing, allocating alias ids ONCE.

        Idempotent on study_key: a second call (resume / re-ingest) returns the
        EXISTING row with its original alias ids — never regenerates them.
        Returns the row dict with an extra "created" bool.
        """
        with closing(self._connect()) as conn:
            existing = conn.execute(
                "SELECT * FROM edge_studies WHERE study_key = ?", (study_key,)
            ).fetchone()
            if existing is not None:
                row = dict(existing)
                row["created"] = False
                return row

            alias_id = str(uuid.uuid4())
            alias_study_uid = generate_uid()
            conn.execute(
                """
                INSERT INTO edge_studies
                    (study_key, alias_id, alias_study_uid, org_id, status,
                     modality, body_part, study_description)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(study_key) DO NOTHING
                """,
                (study_key, alias_id, alias_study_uid, org_id, EdgeStatus.PENDING,
                 modality, body_part, study_description),
            )
            conn.commit()
            # Re-read (covers the race where a concurrent caller inserted first).
            row = dict(conn.execute(
                "SELECT * FROM edge_studies WHERE study_key = ?", (study_key,)
            ).fetchone())
            row["created"] = (row["alias_id"] == alias_id)
            return row

    # ── Compare-and-swap transition ──────────────────────────────────────────
    def transition(self, study_key: str, from_status: str, to_status: str) -> bool:
        """Atomic status transition. Returns True iff this caller won the claim."""
        with closing(self._connect()) as conn:
            cur = conn.execute(
                """
                UPDATE edge_studies
                SET status = ?, updated_at = datetime('now'),
                    claimed_at = datetime('now')
                WHERE study_key = ? AND status = ?
                """,
                (to_status, study_key, from_status),
            )
            conn.commit()
            return cur.rowcount == 1

    def set_file_count(self, study_key: str, count: int) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                "UPDATE edge_studies SET file_count = ?, updated_at = datetime('now') WHERE study_key = ?",
                (count, study_key),
            )
            conn.commit()

    def inc_files_anonymised(self, study_key: str) -> None:
        with closing(self._connect()) as conn:
            conn.execute(
                "UPDATE edge_studies SET files_anonymised = files_anonymised + 1, "
                "updated_at = datetime('now') WHERE study_key = ?",
                (study_key,),
            )
            conn.commit()

    def mark_failed(self, study_key: str, error: str = "") -> None:
        """Terminal failure — not recovered on startup."""
        with closing(self._connect()) as conn:
            conn.execute(
                "UPDATE edge_studies SET status = ?, error = ?, updated_at = datetime('now') "
                "WHERE study_key = ?",
                (EdgeStatus.FAILED, error[:1000], study_key),
            )
            conn.commit()

    def get(self, study_key: str) -> dict | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM edge_studies WHERE study_key = ?", (study_key,)
            ).fetchone()
        return dict(row) if row is not None else None

    def get_by_alias_id(self, alias_id: str) -> dict | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM edge_studies WHERE alias_id = ?", (alias_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def list_by_status(self, status: str) -> list[dict]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM edge_studies WHERE status = ? ORDER BY created_at ASC",
                (status,),
            ).fetchall()
        return [dict(r) for r in rows]

    def recover_orphans(self) -> int:
        """Reset studies stuck in in-progress states back to a resumable state.

        Called once at daemon startup (the SQLite analog of anon_engine orphan
        recovery). `failed` and terminal states are left untouched. Also resets
        SCP studies stuck in 'claimed' (a sweep that crashed mid-flush) back to
        'receiving' so the next sweep re-claims them — re-flush is idempotent via
        register_study. Returns the number of edge_studies rows recovered.
        """
        recovered = 0
        with closing(self._connect()) as conn:
            for stuck, resume_to in _RECOVERY.items():
                cur = conn.execute(
                    "UPDATE edge_studies SET status = ?, updated_at = datetime('now') WHERE status = ?",
                    (resume_to, stuck),
                )
                recovered += cur.rowcount
            conn.execute(
                "UPDATE scp_incoming SET status = 'receiving' WHERE status = 'claimed'"
            )
            conn.commit()
        return recovered

    # ── SCP push-ingest accumulation (transient) ─────────────────────────────
    def scp_record_instance(
        self, study_uid: str, n_bytes: int, *, modality: str | None, body_part: str | None
    ) -> str:
        """Record one received instance for ``study_uid``; reset its idle clock.

        Returns "received" if the instance was counted (study still receiving),
        or "late_after_flush" if the study was already claimed/flushed (the
        caller must NOT stage the bytes — the study has moved on). First-instance
        wins for modality/body_part.
        """
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO scp_incoming (study_uid, status, instance_count, total_bytes, "
                    "modality, body_part) VALUES (?, 'receiving', 0, 0, ?, ?) "
                    "ON CONFLICT(study_uid) DO NOTHING",
                    (study_uid, modality, body_part),
                )
                cur = conn.execute(
                    "UPDATE scp_incoming SET instance_count = instance_count + 1, "
                    "total_bytes = total_bytes + ?, last_received_at = datetime('now') "
                    "WHERE study_uid = ? AND status = 'receiving'",
                    (n_bytes, study_uid),
                )
        return "received" if cur.rowcount == 1 else "late_after_flush"

    def scp_pending_count(self) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM scp_incoming WHERE status = 'receiving'"
            ).fetchone()
        return int(row[0])

    def scp_total_staged_bytes(self) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(total_bytes), 0) FROM scp_incoming WHERE status = 'receiving'"
            ).fetchone()
        return int(row[0])

    def scp_claimable(self, idle_seconds: int, max_age_seconds: int) -> list[dict]:
        """Receiving studies idle past the threshold OR older than max buffer age."""
        idle_mod = f"-{int(idle_seconds)} seconds"
        age_mod = f"-{int(max_age_seconds)} seconds"
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT * FROM scp_incoming WHERE status = 'receiving' AND "
                "(last_received_at <= datetime('now', ?) OR first_received_at <= datetime('now', ?)) "
                "ORDER BY first_received_at ASC",
                (idle_mod, age_mod),
            ).fetchall()
        return [dict(r) for r in rows]

    def scp_claim(self, study_uid: str) -> bool:
        """CAS claim: 'receiving' → 'claimed'. True iff this caller won."""
        with closing(self._connect()) as conn:
            cur = conn.execute(
                "UPDATE scp_incoming SET status = 'claimed' "
                "WHERE study_uid = ? AND status = 'receiving'",
                (study_uid,),
            )
            conn.commit()
        return cur.rowcount == 1

    def scp_delete(self, study_uid: str) -> None:
        with closing(self._connect()) as conn:
            conn.execute("DELETE FROM scp_incoming WHERE study_uid = ?", (study_uid,))
            conn.commit()
