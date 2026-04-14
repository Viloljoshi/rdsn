"""Inbound DICOM C-STORE SCP — receives results delivered by the platform.

The SCP starts as a non-blocking server at module import time, consistent
with the daemon worker pattern used by queue.py. Received files are stored
in memory (newest-first) and broadcast to SSE clients in real time.

This module is imported by app.main so the server starts when Gunicorn
loads the application (--workers 1, single process).
"""

import logging
import threading
from datetime import datetime, timezone

from pynetdicom import AE, AllStoragePresentationContexts, evt

from . import config

logger = logging.getLogger(__name__)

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
    return _SOP_CLASS_NAMES.get(sop_class_uid, f"DICOM ({sop_class_uid[:20]}...)")


def handle_store(event) -> int:
    """Accept each inbound dataset and store metadata in _results."""
    # events module is imported lazily to avoid a circular import at module load
    # (scp.py is imported by main.py which imports events before scp).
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
