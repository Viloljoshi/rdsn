"""Send queue — groups uploaded DICOM files by StudyInstanceUID and sends each
study in a single C-STORE association via a background worker thread.

Usage::

    study_uid = add_study_file("scan.dcm", raw_bytes)
    items = get_status()   # newest first, without raw bytes

Status lifecycle: queued → sending → done | failed

The last MAX_HISTORY completed study entries are retained for display.
Queued and sending entries are always retained.
"""

import io
import logging
import threading
import time
from collections import deque

import pydicom
from pynetdicom import AE

from . import config

# events module is added in Unit 3.  Import defensively so the queue works
# even if the module is absent (e.g. during unit tests that don't mock it).
try:
    from . import events as _events_module
except ImportError:  # pragma: no cover
    _events_module = None  # type: ignore[assignment]

# Worklist is the unified UI state. Import defensively so legacy queue tests
# that don't care about the worklist still work.
try:
    from . import worklist as _worklist_module
except ImportError:  # pragma: no cover
    _worklist_module = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

MAX_HISTORY = 50

# Transfer syntaxes offered to the remote SCP — covers uncompressed and common
# compressed formats (mirrors deliver.py).
_TRANSFER_SYNTAXES = [
    "1.2.840.10008.1.2",        # Implicit VR Little Endian
    "1.2.840.10008.1.2.1",      # Explicit VR Little Endian
    "1.2.840.10008.1.2.2",      # Explicit VR Big Endian (retired but still seen)
    "1.2.840.10008.1.2.4.50",   # JPEG Baseline (Process 1)
    "1.2.840.10008.1.2.4.51",   # JPEG Extended (Process 2 & 4)
    "1.2.840.10008.1.2.4.70",   # JPEG Lossless (Process 14)
    "1.2.840.10008.1.2.4.80",   # JPEG-LS Lossless
    "1.2.840.10008.1.2.4.81",   # JPEG-LS Near-Lossless
    "1.2.840.10008.1.2.4.90",   # JPEG 2000 Lossless Only
    "1.2.840.10008.1.2.4.91",   # JPEG 2000
    "1.2.840.10008.1.2.5",      # RLE Lossless
]

# Insertion-ordered map: study_uid → study entry dict.
# Each entry: {study_uid, display_name, files, status, error, files_total, files_sent}
_studies: dict[str, dict] = {}
# UIDs of studies that are waiting to be picked up by the worker.
_pending_studies: deque[str] = deque()
_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _broadcast(payload: dict) -> None:
    """Fire-and-forget broadcast; never raises."""
    try:
        # Prefer the module injected at import time; tests may swap _events_module.
        mod = _events_module
        if mod is not None and hasattr(mod, "broadcast"):
            mod.broadcast(payload)
    except Exception:  # pragma: no cover
        logger.debug("events.broadcast() failed — ignoring", exc_info=True)


def _study_snapshot(entry: dict) -> dict:
    """Return a copy of a study entry without the raw ``files`` bytes."""
    return {k: v for k, v in entry.items() if k != "files"}


def _trim_history() -> None:
    """Drop oldest completed study entries beyond MAX_HISTORY.

    Must be called with ``_lock`` held.
    """
    completed_uids = [
        uid for uid, e in _studies.items() if e["status"] in ("done", "failed")
    ]
    excess = len(completed_uids) - MAX_HISTORY
    if excess > 0:
        for uid in completed_uids[:excess]:
            del _studies[uid]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _parse_dicom_header(filename: str, data: bytes) -> tuple[str, str]:
    """Parse DICOM header to extract study UID and display name.

    Returns ``(study_uid, display_name)``. Falls back to ``file:{filename}``
    when pydicom cannot parse the data.
    """
    try:
        ds = pydicom.dcmread(io.BytesIO(data), stop_before_pixels=True)
        raw_uid = getattr(ds, "StudyInstanceUID", None)
        study_uid = str(raw_uid) if raw_uid else f"file:{filename}"
        pn = getattr(ds, "PatientName", None)
        if pn:
            display_name = str(pn)
        else:
            display_name = study_uid[-12:] if len(study_uid) > 12 else study_uid
    except Exception:
        study_uid = f"file:{filename}"
        display_name = filename
    return study_uid, display_name


def _insert_file(study_uid: str, display_name: str, data: bytes) -> bool:
    """Insert one file into the queue under ``_lock`` (caller must hold it).

    Returns True if a new study entry was created (added to _pending_studies),
    False if the file was appended to an existing entry.
    """
    if study_uid in _studies:
        entry = _studies[study_uid]
        if entry["status"] in ("queued", "sending"):
            entry["files"].append(data)
            entry["files_total"] += 1
            return False
        # Study already completed (done/failed) — treat as a fresh submission.

    entry = {
        "study_uid": study_uid,
        "display_name": display_name,
        "files": [data],
        "status": "queued",
        "error": None,
        "files_total": 1,
        "files_sent": 0,
    }
    _studies[study_uid] = entry
    _pending_studies.append(study_uid)
    _trim_history()
    return True


def add_study_file(filename: str, data: bytes) -> str:
    """Queue ``data`` for C-STORE, grouped by StudyInstanceUID.

    Returns the ``study_uid`` under which the file was registered.
    """
    study_uid, display_name = _parse_dicom_header(filename, data)

    with _lock:
        _insert_file(study_uid, display_name, data)

    _broadcast({
        "type": "queue_update",
        "study_uid": study_uid,
        "status": _studies[study_uid]["status"],
        "files_total": _studies[study_uid]["files_total"],
        "files_sent": _studies[study_uid]["files_sent"],
    })
    if _worklist_module is not None:
        try:
            _worklist_module.record_upload(study_uid, filename, data)
        except Exception:  # pragma: no cover
            logger.debug("worklist.record_upload failed — ignoring", exc_info=True)
    return study_uid


def add_study_files_batch(files: list[tuple[str, bytes]]) -> int:
    """Add multiple DICOM files to the send queue atomically.

    All files are grouped by StudyInstanceUID. DICOM header parsing happens
    outside the lock (CPU-intensive), then all insertions happen under a single
    lock acquisition — preventing the worker thread from picking up a partial
    batch.

    Returns the total number of files queued.
    """
    if not files:
        return 0

    # Parse all headers outside the lock
    parsed: list[tuple[str, str, bytes]] = []
    for filename, data in files:
        study_uid, display_name = _parse_dicom_header(filename, data)
        parsed.append((study_uid, display_name, data))

    # Insert all under a single lock acquisition
    new_studies: set[str] = set()
    with _lock:
        for study_uid, display_name, data in parsed:
            is_new = _insert_file(study_uid, display_name, data)
            if is_new:
                new_studies.add(study_uid)

    # Broadcast one event per study with final totals
    seen: set[str] = set()
    for study_uid, _, _ in parsed:
        if study_uid in seen:
            continue
        seen.add(study_uid)
        entry = _studies.get(study_uid)
        if entry:
            _broadcast({
                "type": "queue_update",
                "study_uid": study_uid,
                "status": entry["status"],
                "files_total": entry["files_total"],
                "files_sent": entry["files_sent"],
            })

    # Mirror every uploaded file into the worklist (one record_upload call per
    # file so files_received increments accurately).
    if _worklist_module is not None:
        for study_uid, _, data in parsed:
            try:
                _worklist_module.record_upload(study_uid, "", data)
            except Exception:  # pragma: no cover
                logger.debug("worklist.record_upload failed — ignoring", exc_info=True)

    return len(parsed)


def get_status() -> list[dict]:
    """Return all tracked study entries, newest first, without raw bytes."""
    with _lock:
        return [_study_snapshot(e) for e in reversed(list(_studies.values()))]


def get_study_status(study_uid: str) -> dict | None:
    """Return a copy of the study entry (without raw bytes), or None."""
    with _lock:
        entry = _studies.get(study_uid)
        if entry is None:
            return None
        return _study_snapshot(entry)


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------

def _worker() -> None:
    """Drain _pending_studies one study at a time, each in one association."""
    while True:
        study_uid: str | None = None
        with _lock:
            if _pending_studies:
                study_uid = _pending_studies.popleft()

        if study_uid is None:
            time.sleep(0.5)
            continue

        try:
            _send_study(study_uid)
        except Exception:
            logger.exception("Worker: unhandled error sending study %s — marking failed", study_uid)
            with _lock:
                entry = _studies.get(study_uid)
                if entry:
                    entry["status"] = "failed"
                    entry["error"] = "Unexpected send error — check logs"


def _send_study(study_uid: str) -> None:
    """Send all files for *study_uid* in a single C-STORE association."""
    # ── Mark as sending ───────────────────────────────────────────────────────
    with _lock:
        entry = _studies.get(study_uid)
        if entry is None:
            logger.warning("Worker: study_uid %s vanished from _studies", study_uid)
            return
        entry["status"] = "sending"
        # Snapshot the file list at this moment.  New files arriving after this
        # point will be picked up on the *next* time this study is dequeued
        # (if status reverts to queued on re-submission after done/failed).
        files_snapshot = list(entry["files"])

    _broadcast({
        "type": "queue_update",
        "study_uid": study_uid,
        "status": "sending",
        "files_total": entry["files_total"],
        "files_sent": entry["files_sent"],
    })

    # ── Build AE — add presentation contexts for every file in the batch ─────
    # Track added contexts to avoid hitting the 128-context DICOM limit when
    # the study contains many files with the same SOP class / transfer syntax.
    ae = AE(ae_title="PACS_SIM")
    _added_standard: set[str] = set()        # SOP UIDs with standard TS list
    _added_exact: set[tuple[str, str]] = set()  # (SOP UID, exact TS) pairs
    for raw in files_snapshot:
        try:
            ds = pydicom.dcmread(io.BytesIO(raw), stop_before_pixels=True)
        except Exception:
            continue
        sop_uid = getattr(ds, "SOPClassUID", None)
        if sop_uid:
            sop_str = str(sop_uid)
            if sop_str not in _added_standard:
                ae.add_requested_context(sop_str, _TRANSFER_SYNTAXES)
                _added_standard.add(sop_str)
            # Always propose a dedicated context for the file's exact transfer
            # syntax. When the standard list has many options the SCP picks the
            # first it supports (often Implicit VR LE); this separate proposal
            # guarantees an accepted context that matches the file's encoding so
            # send_c_store() can find it.
            file_ts = getattr(getattr(ds, "file_meta", None), "TransferSyntaxUID", None)
            if file_ts:
                key = (sop_str, str(file_ts))
                if key not in _added_exact:
                    ae.add_requested_context(sop_str, [str(file_ts)])
                    _added_exact.add(key)

    # ── Open one association for the whole study ──────────────────────────────
    ae.network_timeout = 30
    assoc = ae.associate(
        config.DICOM_SCP_HOST,
        config.DICOM_SCP_PORT,
        ae_title=config.DICOM_AE_TITLE,
    )

    if not assoc.is_established:
        _set_study_failed(
            study_uid,
            f"Could not connect to {config.DICOM_SCP_HOST}:{config.DICOM_SCP_PORT} "
            f"(AE title: {config.DICOM_AE_TITLE})",
        )
        return

    success = True
    error_msg: str | None = None

    try:
        for idx, raw in enumerate(files_snapshot):
            try:
                ds = pydicom.dcmread(io.BytesIO(raw))
            except Exception as exc:
                success = False
                error_msg = f"Cannot parse DICOM file {idx + 1}: {exc}"
                logger.warning("Worker: %s — %s", study_uid, error_msg)
                break

            status = assoc.send_c_store(ds)
            if status is None or (hasattr(status, "Status") and status.Status != 0x0000):
                code = getattr(status, "Status", None)
                error_msg = (
                    f"C-STORE returned status 0x{code:04X}" if isinstance(code, int)
                    else "C-STORE returned no status (connection lost)"
                )
                success = False
                logger.warning("Worker: C-STORE non-success for %s: %s", study_uid, error_msg)
                break

            with _lock:
                _studies[study_uid]["files_sent"] += 1

            logger.debug("Worker: sent file %d/%d for study %s", idx + 1, len(files_snapshot), study_uid)
    finally:
        try:
            assoc.release()
        except Exception:
            logger.exception("Worker: assoc.release() raised for study %s — continuing", study_uid)

    # ── Final status ──────────────────────────────────────────────────────────
    if success:
        with _lock:
            entry = _studies[study_uid]
            entry["status"] = "done"
            files_total = entry["files_total"]
            files_sent = entry["files_sent"]
        _broadcast({
            "type": "queue_update",
            "study_uid": study_uid,
            "status": "done",
            "files_total": files_total,
            "files_sent": files_sent,
        })
        logger.info("Worker: study %s sent successfully (%d file(s))", study_uid, len(files_snapshot))
    else:
        _set_study_failed(study_uid, error_msg or "Unknown error")

    with _lock:
        _trim_history()


def _set_study_failed(study_uid: str, error: str) -> None:
    """Mark study as failed and broadcast."""
    with _lock:
        entry = _studies.get(study_uid)
        if entry is None:
            return
        entry["status"] = "failed"
        entry["error"] = error
        files_total = entry["files_total"]
        files_sent = entry["files_sent"]
    logger.warning("Worker: study %s FAILED — %s", study_uid, error)
    _broadcast({
        "type": "queue_update",
        "study_uid": study_uid,
        "status": "failed",
        "files_total": files_total,
        "files_sent": files_sent,
    })


# Start the background worker thread once at module import.
_worker_thread = threading.Thread(target=_worker, daemon=True, name="dicom-send-worker")
_worker_thread.start()
