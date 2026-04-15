"""Inbound DICOM C-STORE SCP — receives results delivered by the platform.

The SCP starts as a non-blocking server at module import time when the
PACS_SCP_AUTOSTART environment variable is set to "1" (the default in Docker).
Tests set PACS_SCP_AUTOSTART=0 via monkeypatch.setenv before importing this
module to prevent binding a real network port during test collection.

Received files are stored in memory (newest-first, capped at MAX_RESULTS) and
broadcast to SSE clients in real time.
"""

import logging
import os
import threading
from datetime import datetime, timezone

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


def handle_store(event) -> int:
    """Accept each inbound dataset and store metadata in _results."""
    # events module is imported lazily; scp.py is loaded before events finishes
    # initialising when imported transitively through main.py.
    from . import events as _events_module

    ds = event.dataset
    sop_instance_uid = str(getattr(ds, "SOPInstanceUID", "unknown"))
    sop_class_uid = str(getattr(ds, "SOPClassUID", ""))
    sop_class_desc = _sop_class_description(sop_class_uid)

    entry = {
        "filename": f"{sop_instance_uid}.dcm",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "sop_class_desc": sop_class_desc,
        "sop_instance_uid": sop_instance_uid,
    }

    with _lock:
        _results.insert(0, entry)  # newest first
        if len(_results) > MAX_RESULTS:
            del _results[MAX_RESULTS:]

    logger.info("Result received: %s (%s)", sop_instance_uid, sop_class_desc)

    try:
        _events_module.broadcast({"type": "result_received", **entry})
    except Exception:
        logger.debug("events.broadcast failed — ignoring", exc_info=True)

    return 0x0000  # C-STORE Success


def get_results() -> list[dict]:
    """Return all received results, newest first."""
    with _lock:
        return list(_results)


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
