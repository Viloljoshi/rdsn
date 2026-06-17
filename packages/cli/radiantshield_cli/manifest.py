"""Resumable job manifest — the CLI-side analogue of the platform's crash-safe
``*_processing`` orphan recovery (plan §7).

Every bulk run owns a directory ``~/.radiantshield/jobs/<job-id>/`` containing
``manifest.jsonl``: an append-only event log. Each line is one JSON record. The
first line is a job header; every subsequent line is an item-state event. The
latest event per item key wins, so the log can be replayed on ``--resume`` to
reconstruct exactly which items are already ``confirmed`` and can be skipped.

Append-only + last-writer-wins means a crash mid-write loses at most the final
partial line; replay tolerates it (a truncated trailing line is ignored).

Item lifecycle: ``pending → sent → confirmed`` (happy path), with ``failed`` as
the terminal error state. (``spooled`` is reserved for the agent's receive→relay
path where bytes are written to a local spool before sending.)
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal

ItemState = Literal["pending", "spooled", "sent", "confirmed", "failed"]

_HEADER = "__job__"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class Item:
    key: str
    state: ItemState = "pending"
    attempts: int = 0
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    updated_at: str = field(default_factory=_now)


class Manifest:
    """Append-only, replay-on-load job ledger.

    Thread-safe: bulk runs update item state from a worker pool.
    """

    def __init__(self, path: Path, *, kind: str, job_id: str) -> None:
        self.path = path
        self.kind = kind
        self.job_id = job_id
        self._items: dict[str, Item] = {}
        self._lock = threading.Lock()
        self._fh = None  # opened lazily on first write

    # ── Construction ──────────────────────────────────────────────────────────
    @classmethod
    def create(cls, jobs_dir: Path, *, kind: str, job_id: str) -> "Manifest":
        """Create a fresh job directory + manifest with a header line."""
        job_dir = jobs_dir / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        m = cls(job_dir / "manifest.jsonl", kind=kind, job_id=job_id)
        m._append({"type": _HEADER, "kind": kind, "job_id": job_id, "created_at": _now()})
        return m

    @classmethod
    def open(cls, jobs_dir: Path, job_id: str) -> "Manifest":
        """Reopen an existing job and replay its events to rebuild item state."""
        path = jobs_dir / job_id / "manifest.jsonl"
        if not path.is_file():
            raise FileNotFoundError(f"No manifest for job {job_id!r} at {path}")
        kind = "unknown"
        items: dict[str, Item] = {}
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    # Tolerate a truncated trailing line from a crash mid-write.
                    continue
                if rec.get("type") == _HEADER:
                    kind = rec.get("kind", kind)
                    continue
                key = rec.get("key")
                if key is None:
                    continue
                items[key] = Item(
                    key=key,
                    state=rec.get("state", "pending"),
                    attempts=rec.get("attempts", 0),
                    error=rec.get("error"),
                    meta=rec.get("meta", {}),
                    updated_at=rec.get("updated_at", _now()),
                )
        m = cls(path, kind=kind, job_id=job_id)
        m._items = items
        return m

    # ── Low-level append ──────────────────────────────────────────────────────
    def _append(self, record: dict) -> None:
        if self._fh is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = self.path.open("a", encoding="utf-8")
        self._fh.write(json.dumps(record, sort_keys=True) + "\n")
        self._fh.flush()

    # ── Public API ────────────────────────────────────────────────────────────
    def add(self, key: str, *, meta: dict[str, Any] | None = None) -> Item:
        """Register an item if absent. Returns the (existing or new) item."""
        with self._lock:
            existing = self._items.get(key)
            if existing is not None:
                return existing
            item = Item(key=key, meta=meta or {})
            self._items[key] = item
            self._append(self._record(item))
            return item

    def set_state(
        self,
        key: str,
        state: ItemState,
        *,
        error: str | None = None,
        bump_attempt: bool = False,
        meta: dict[str, Any] | None = None,
    ) -> Item:
        with self._lock:
            item = self._items.get(key)
            if item is None:
                item = Item(key=key)
                self._items[key] = item
            item.state = state
            item.error = error
            if bump_attempt:
                item.attempts += 1
            if meta:
                item.meta.update(meta)
            item.updated_at = _now()
            self._append(self._record(item))
            return item

    def _record(self, item: Item) -> dict:
        return {
            "key": item.key,
            "state": item.state,
            "attempts": item.attempts,
            "error": item.error,
            "meta": item.meta,
            "updated_at": item.updated_at,
        }

    def items(self) -> list[Item]:
        with self._lock:
            return list(self._items.values())

    def pending(self) -> list[Item]:
        """Items still needing work — everything not ``confirmed``.

        ``failed`` items are included so a resume retries them; callers that
        want to skip exhausted retries should check ``attempts``.
        """
        with self._lock:
            return [it for it in self._items.values() if it.state != "confirmed"]

    def is_confirmed(self, key: str) -> bool:
        with self._lock:
            item = self._items.get(key)
            return item is not None and item.state == "confirmed"

    def summary(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        with self._lock:
            for it in self._items.values():
                counts[it.state] = counts.get(it.state, 0) + 1
        return counts

    def iter_items(self) -> Iterator[Item]:
        yield from self.items()

    def close(self) -> None:
        with self._lock:
            if self._fh is not None:
                self._fh.close()
                self._fh = None

    def __enter__(self) -> "Manifest":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
