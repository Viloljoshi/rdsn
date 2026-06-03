"""Inbound DICOM C-STORE SCP — receives results delivered by the platform.

The SCP starts as a non-blocking server at module import time when the
PACS_SCP_AUTOSTART environment variable is set to "1" (the default in Docker).
Tests set PACS_SCP_AUTOSTART=0 via monkeypatch.setenv before importing this
module to prevent binding a real network port during test collection.

Received files are stored in memory (newest-first, capped at MAX_RESULTS) and
broadcast to SSE clients in real time.
"""

import io
import logging
import os
import threading
from datetime import datetime, timezone

import pydicom
from pynetdicom import AE, AllStoragePresentationContexts, evt

from . import config

logger = logging.getLogger(__name__)

MAX_RESULTS = 500

_results: list[dict] = []
_lock = threading.Lock()

_SOP_CLASS_NAMES: dict[str, str] = {
    "1.2.840.10008.5.1.4.1.1.88.11": "Basic Text SR",
    "1.2.840.10008.5.1.4.1.1.88.22": "Enhanced SR",
    "1.2.840.10008.5.1.4.1.1.88.33": "Comprehensive SR",
    "1.2.840.10008.5.1.4.1.1.2": "CT Image",
    "1.2.840.10008.5.1.4.1.1.4": "MR Image",
    "1.2.840.10008.5.1.4.1.1.128": "PET Image",
    "1.2.840.10008.5.1.4.1.1.7": "Secondary Capture",
}


def _sop_class_description(sop_class_uid: str) -> str:
    """Return a human-readable name for a SOP class UID."""
    if sop_class_uid in _SOP_CLASS_NAMES:
        return _SOP_CLASS_NAMES[sop_class_uid]
    truncated = sop_class_uid[:20]
    suffix = "..." if len(sop_class_uid) > 20 else ""
    return f"DICOM ({truncated}{suffix})"


def _extract_sr_text(ds) -> str | None:
    """Return the concatenated TextValue from an SR's ContentSequence, or None.

    Safe against missing fields, non-SR datasets, and malformed sequences —
    returns None on any error rather than raising. Multiple TEXT items are
    joined with newlines in document order.
    """
    try:
        content = getattr(ds, "ContentSequence", None)
        if not content:
            return None
        texts = []
        for item in content:
            if str(getattr(item, "ValueType", "")) == "TEXT":
                value = getattr(item, "TextValue", None)
                if value:
                    texts.append(str(value))
        if not texts:
            return None
        return "\n".join(texts)
    except Exception:
        return None


def handle_store(event) -> int:
    """Accept each inbound dataset and store metadata in _results.

    For Basic Text SR (and other SR variants), also extract the report text
    and link the result to the worklist by StudyInstanceUID. C-STORE
    success status is returned regardless of bookkeeping outcomes.
    """
    # events module is imported lazily; scp.py is loaded before events finishes
    # initialising when imported transitively through main.py.
    from . import events as _events_module

    ds = event.dataset
    sop_instance_uid = str(getattr(ds, "SOPInstanceUID", "unknown"))
    sop_class_uid = str(getattr(ds, "SOPClassUID", ""))
    sop_class_desc = _sop_class_description(sop_class_uid)
    study_instance_uid = str(getattr(ds, "StudyInstanceUID", "")) or None

    # Source AE title from the requesting association (best-effort).
    try:
        source_ae = getattr(event.assoc.requestor, "ae_title", "").strip() or None
    except Exception:
        source_ae = None

    report_text = _extract_sr_text(ds)
    timestamp = datetime.now(timezone.utc).isoformat()

    # Serialise the dataset to raw DICOM bytes for the download endpoint.
    # Failure is non-fatal — dicom_bytes stays None and C-STORE still succeeds.
    dicom_bytes: bytes | None = None
    try:
        buf = io.BytesIO()
        pydicom.dcmwrite(buf, ds, write_like_original=False)
        dicom_bytes = buf.getvalue()
    except Exception:
        logger.debug("scp: could not serialise dataset to bytes — skipping", exc_info=True)

    entry = {
        "filename": f"{sop_instance_uid}.dcm",
        "timestamp": timestamp,
        "sop_class_desc": sop_class_desc,
        "sop_instance_uid": sop_instance_uid,
        "study_instance_uid": study_instance_uid,
        "report_text": report_text,
        "source_ae": source_ae,
        "dicom_bytes": dicom_bytes,
    }

    with _lock:
        _results.insert(0, entry)  # newest first
        if len(_results) > MAX_RESULTS:
            del _results[MAX_RESULTS:]

    logger.info("Result received: %s (%s)", sop_instance_uid, sop_class_desc)

    # Exclude dicom_bytes from the SSE broadcast — it must not travel over the wire.
    broadcast_payload = {k: v for k, v in entry.items() if k != "dicom_bytes"}
    try:
        _events_module.broadcast({"type": "result_received", **broadcast_payload})
    except Exception:
        logger.debug("events.broadcast failed — ignoring", exc_info=True)

    # Link to the worklist so the row's Result + AI checkpoints flip and the
    # SR text becomes available in the row detail panel. Only meaningful when
    # the SR carries a StudyInstanceUID; lazy-row creation is safe for the
    # case where the PACS Simulator never sent the originating study.
    if study_instance_uid:
        try:
            from . import worklist as _worklist_module

            _worklist_module.apply_result(
                study_instance_uid,
                report_text=report_text,
                sop_class_desc=sop_class_desc,
                source_ae=source_ae,
                received_at=timestamp,
                sop_instance_uid=sop_instance_uid,
            )
        except Exception:
            logger.debug("worklist.apply_result failed — ignoring", exc_info=True)

    return 0x0000  # C-STORE Success


def get_results() -> list[dict]:
    """Return all received results, newest first."""
    with _lock:
        return list(_results)


def get_result_bytes(sop_instance_uid: str) -> bytes | None:
    """Return the raw DICOM bytes for the given SOP Instance UID, or None.

    Returns None when the UID is not in the results list (not found, evicted,
    or serialisation failed at receive time).
    """
    with _lock:
        for entry in _results:
            if entry.get("sop_instance_uid") == sop_instance_uid:
                return entry.get("dicom_bytes")
    return None


def reset() -> None:
    """Clear all received results. Demo-only; called from /api/worklist/reset."""
    with _lock:
        _results.clear()


# ── Start the SCP at module import time (non-blocking) ───────────────────────
# Set PACS_SCP_AUTOSTART=0 in test environments to prevent binding the real port.

if os.environ.get("PACS_SCP_AUTOSTART", "1") == "1":
    _ae = AE(ae_title=config.SCP_AE_TITLE)
    _ae.supported_contexts = AllStoragePresentationContexts

    _server = _ae.start_server(
        ("0.0.0.0", config.SCP_PORT),
        block=False,
        evt_handlers=[(evt.EVT_C_STORE, handle_store)],
    )
    logger.info(
        "Inbound SCP listening on port %d (AE: %s)", config.SCP_PORT, config.SCP_AE_TITLE
    )
