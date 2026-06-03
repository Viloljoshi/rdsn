"""Unified worklist state for the PACS Simulator.

This module is the single source of truth for the worklist UI. It owns:

* The cached set of original DICOM headers parsed at upload time, keyed by
  ``StudyInstanceUID``. PHI never leaves this process — these headers are the
  pre-anonymisation values the PACS Simulator legitimately holds as the
  uploading client.
* The mapping from ``StudyInstanceUID`` to the platform's ``alias_id``,
  learned from the first webhook payload that carries both.
* Four lifecycle checkpoints per study (``sent``, ``anon``, ``ai``,
  ``result``) derived from the status webhooks the platform already emits
  (``receiving``, ``received``, ``anonymising``, ``anonymised``,
  ``ai_completed``) and from the local ``apply_result`` call made by the SCP
  when an SR arrives.
* The parsed AI vendor SR report text + metadata for the most recent result
  per study.

State is in-process only and bounded; ``reset()`` is exposed so the demo
toolbar can clear it without restarting the container.

Update broadcasts go out as ``worklist_update`` SSE events via
``events.broadcast``.
"""

from __future__ import annotations

import io
import logging
import threading
from datetime import datetime, timezone
from typing import Any

import pydicom

logger = logging.getLogger(__name__)

# Bound the worklist to avoid leaking memory across long-running demo sessions.
MAX_ENTRIES = 100

# DICOM tags cached on upload. Order is meaningful — the PHI-diff table on the
# frontend renders rows in this order.
_HEADER_TAGS: tuple[str, ...] = (
    "PatientName",
    "PatientID",
    "PatientBirthDate",
    "PatientSex",
    "AccessionNumber",
    "StudyDate",
    "StudyTime",
    "StudyDescription",
    "Modality",
    "StudyInstanceUID",
    "SeriesInstanceUID",
    "SOPInstanceUID",
    "InstitutionName",
    "ReferringPhysicianName",
    "OperatorsName",
    "StationName",
)

# Webhook status → checkpoint state transitions. Each tuple updates the four
# checkpoint flags in (sent, anon, ai, result) order. ``None`` means "leave
# this checkpoint alone".
#
# `ai` advances to "pending" on `anonymised` because the AI routing branch
# emits no intermediate webhooks (forwarding/forwarded/results_received are
# DB-only). `ai` flips to "done" on `ai_completed` or — independently —
# whenever the local SCP receives an SR (handled by ``apply_result``).
_STATUS_TRANSITIONS: dict[str, tuple[str | None, str | None, str | None, str | None]] = {
    "receiving":          ("pending", None,      None,      None),
    "received":           ("done",    None,      None,      None),
    "anonymising":        ("done",    "pending", None,      None),
    "anonymised":         ("done",    "done",    "pending", None),
    "forwarding":         ("done",    "done",    "pending", None),
    "forwarded":          ("done",    "done",    "pending", None),
    "ai_result_received": ("done",    "done",    "done",    None),
    "ai_completed":       ("done",    "done",    "done",    None),
    "forwarding_failed":  ("done",    "done",    "failed",  None),
    "ai_result_failed":   ("done",    "done",    "failed",  None),
    "blocked":            ("done",    "done",    "failed",  None),
}

# Status values that represent a successful delivery (the AI vendor's SR
# arrived at the platform, as opposed to a forwarding failure). Used by the
# UI to short-circuit polling.
_AI_TERMINAL_STATUSES = frozenset(
    {"ai_completed", "ai_result_received", "ai_result_available", "ai_result_delivered"}
)


_entries: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()


# ── Internal helpers ────────────────────────────────────────────────────────


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _broadcast(payload: dict[str, Any]) -> None:
    """Fire-and-forget broadcast to SSE clients. Imports lazily to avoid a
    circular import chain at module load time."""
    try:
        from . import events as _events_module

        _events_module.broadcast(payload)
    except Exception:  # pragma: no cover
        logger.debug("worklist._broadcast failed — ignoring", exc_info=True)


def _new_entry(study_uid: str) -> dict[str, Any]:
    return {
        "study_uid": study_uid,
        "alias_id": None,
        "headers": {tag: None for tag in _HEADER_TAGS},
        "files_received": 0,
        "checkpoints": {
            "sent": "none",
            "anon": "none",
            "ai": "none",
            "result": "none",
        },
        "last_status": None,
        "report_text": None,
        "report_received_at": None,
        "report_source_ae": None,
        "report_sop_class": None,
        "report_sop_instance_uid": None,
        "uploaded_at": None,
        "updated_at": _now_iso(),
    }


def _parse_headers(data: bytes) -> dict[str, Any]:
    """Extract the cached tag set from raw DICOM bytes. Missing tags are None.

    Never raises — returns an all-``None`` map on parse failure.
    """
    out: dict[str, Any] = {tag: None for tag in _HEADER_TAGS}
    try:
        ds = pydicom.dcmread(io.BytesIO(data), stop_before_pixels=True)
    except Exception:
        return out
    for tag in _HEADER_TAGS:
        value = getattr(ds, tag, None)
        if value is None or value == "":
            out[tag] = None
        else:
            try:
                out[tag] = str(value)
            except Exception:
                out[tag] = None
    return out


def _trim_locked() -> None:
    """Drop oldest entries beyond MAX_ENTRIES. Caller must hold ``_lock``."""
    if len(_entries) <= MAX_ENTRIES:
        return
    by_updated = sorted(_entries.items(), key=lambda kv: kv[1]["updated_at"])
    excess = len(_entries) - MAX_ENTRIES
    for uid, _ in by_updated[:excess]:
        del _entries[uid]


def _entry_snapshot(entry: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow-copied view safe to hand to JSON / SSE consumers."""
    return {
        "study_uid": entry["study_uid"],
        "alias_id": entry["alias_id"],
        "headers": dict(entry["headers"]),
        "files_received": entry["files_received"],
        "checkpoints": dict(entry["checkpoints"]),
        "last_status": entry["last_status"],
        "report_text": entry["report_text"],
        "report_received_at": entry["report_received_at"],
        "report_source_ae": entry["report_source_ae"],
        "report_sop_class": entry["report_sop_class"],
        "report_sop_instance_uid": entry["report_sop_instance_uid"],
        "uploaded_at": entry["uploaded_at"],
        "updated_at": entry["updated_at"],
    }


# ── Public API ──────────────────────────────────────────────────────────────


def record_upload(study_uid: str, filename: str, data: bytes) -> dict[str, Any]:
    """Record one uploaded DICOM file in the worklist.

    On the first file for a study, parses and caches the full header set. On
    subsequent files for the same study, only increments ``files_received``;
    headers are not re-parsed.

    Always emits a ``worklist_update`` SSE event with the latest snapshot.
    """
    headers = _parse_headers(data)

    with _lock:
        entry = _entries.get(study_uid)
        if entry is None:
            entry = _new_entry(study_uid)
            entry["headers"] = headers
            entry["uploaded_at"] = _now_iso()
            _entries[study_uid] = entry
        entry["files_received"] += 1
        entry["updated_at"] = _now_iso()
        _trim_locked()
        snap = _entry_snapshot(entry)

    _broadcast({"type": "worklist_update", **snap})
    return snap


def apply_webhook(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Apply a platform status webhook to the worklist.

    The webhook payload shape is fixed by ``shared.event_publisher``:
    ``{type, study_instance_uid, alias_id, org_id, status}``. Unknown
    statuses leave checkpoint state untouched but still update
    ``last_status`` and learn ``alias_id`` if it appeared for the first
    time.

    Returns the updated snapshot (or ``None`` if the payload is unusable).
    Emits a ``worklist_update`` SSE event on any change.
    """
    if not isinstance(payload, dict):
        logger.warning("apply_webhook: ignoring non-dict payload")
        return None

    study_uid = payload.get("study_instance_uid")
    alias_id = payload.get("alias_id")
    status = payload.get("status")
    if not study_uid:
        # Some events (e.g. orphan jobs) lack a study_instance_uid; ignored.
        return None

    with _lock:
        entry = _entries.get(study_uid)
        if entry is None:
            entry = _new_entry(study_uid)
            entry["uploaded_at"] = _now_iso()
            _entries[study_uid] = entry
        if alias_id and not entry["alias_id"]:
            entry["alias_id"] = alias_id
        if status:
            entry["last_status"] = status
            transitions = _STATUS_TRANSITIONS.get(status)
            if transitions:
                sent_t, anon_t, ai_t, result_t = transitions
                if sent_t is not None:
                    entry["checkpoints"]["sent"] = sent_t
                if anon_t is not None:
                    entry["checkpoints"]["anon"] = anon_t
                if ai_t is not None:
                    entry["checkpoints"]["ai"] = ai_t
                if result_t is not None:
                    entry["checkpoints"]["result"] = result_t
        entry["updated_at"] = _now_iso()
        _trim_locked()
        snap = _entry_snapshot(entry)

    _broadcast({"type": "worklist_update", **snap})
    return snap


def apply_result(
    study_uid: str,
    *,
    report_text: str | None,
    sop_class_desc: str | None = None,
    source_ae: str | None = None,
    received_at: str | None = None,
    sop_instance_uid: str | None = None,
) -> dict[str, Any]:
    """Record arrival of an AI vendor SR for ``study_uid``.

    Marks the ``result`` checkpoint done and the ``ai`` checkpoint done (the
    SR's existence implies the AI step completed successfully). If the
    ``study_uid`` is not yet in the worklist (e.g. an SR arrived for a
    study the PACS Simulator never sent), a minimal lazy entry is created
    with all upstream checkpoints marked done so the row reflects reality.
    """
    received_at = received_at or _now_iso()

    with _lock:
        entry = _entries.get(study_uid)
        if entry is None:
            entry = _new_entry(study_uid)
            entry["uploaded_at"] = received_at
            entry["checkpoints"]["sent"] = "done"
            entry["checkpoints"]["anon"] = "done"
            _entries[study_uid] = entry
        entry["checkpoints"]["ai"] = "done"
        entry["checkpoints"]["result"] = "done"
        entry["report_text"] = report_text
        entry["report_received_at"] = received_at
        entry["report_source_ae"] = source_ae
        entry["report_sop_class"] = sop_class_desc
        entry["report_sop_instance_uid"] = sop_instance_uid
        entry["updated_at"] = _now_iso()
        _trim_locked()
        snap = _entry_snapshot(entry)

    _broadcast({"type": "worklist_update", **snap})
    return snap


def snapshot() -> list[dict[str, Any]]:
    """Return all entries as a list, newest-updated first."""
    with _lock:
        return sorted(
            (_entry_snapshot(e) for e in _entries.values()),
            key=lambda e: e["updated_at"],
            reverse=True,
        )


def get(study_uid: str) -> dict[str, Any] | None:
    with _lock:
        entry = _entries.get(study_uid)
        return _entry_snapshot(entry) if entry is not None else None


def reset() -> None:
    """Clear all worklist state. Demo-only; not a graceful state migration."""
    with _lock:
        _entries.clear()


def is_ai_terminal(status: str | None) -> bool:
    """Helper for callers that want to know whether a status implies the AI
    step has completed successfully."""
    return bool(status) and status in _AI_TERMINAL_STATUSES
