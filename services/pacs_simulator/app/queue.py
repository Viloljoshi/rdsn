"""Send queue — background thread that drains a deque of DICOM files via C-STORE.

Each file added via ``add_file()`` is queued as a dict and sent sequentially
(one active C-STORE association at a time) by a daemon thread started at import
time. Status transitions: queued → sending → done | failed.

The last MAX_HISTORY completed items are retained for display. Queued and
sending items are always retained.

Usage::

    item_id = add_file("study.dcm", raw_bytes)
    items = get_status()   # [{"id": ..., "filename": ..., "status": ..., "error": ...}]
"""

import io
import logging
import threading
import time
import uuid
from collections import deque

import pydicom
from pynetdicom import AE
from pynetdicom.sop_class import CTImageStorage, MRImageStorage, SecondaryCaptureImageStorage

from . import config

logger = logging.getLogger(__name__)

MAX_HISTORY = 50

# Deque of pending items (not yet picked up by the worker thread).
_pending: deque[dict] = deque()
# All items ever added, in insertion order — used for status display.
_all_items: list[dict] = []
_lock = threading.Lock()

# Broad list of storage SOP classes accepted by the SCP.
_STORAGE_CLASSES = [
    CTImageStorage,
    MRImageStorage,
    SecondaryCaptureImageStorage,
    "1.2.840.10008.5.1.4.1.1.6.1",  # US Image Storage
    "1.2.840.10008.5.1.4.1.1.128",  # PET Image Storage
    "1.2.840.10008.5.1.4.1.1.481.1",# RT Image Storage
]


def add_file(filename: str, data: bytes) -> str:
    """Add a DICOM file to the send queue. Returns the item's unique ID."""
    item_id = str(uuid.uuid4())
    item = {"id": item_id, "filename": filename, "data": data, "status": "queued", "error": None}
    with _lock:
        _pending.append(item)
        _all_items.append(item)
        _trim_history()
    return item_id


def get_status() -> list[dict]:
    """Return a snapshot of all tracked items, newest first, without raw data."""
    with _lock:
        return [
            {
                "id": item["id"],
                "filename": item["filename"],
                "status": item["status"],
                "error": item["error"],
            }
            for item in reversed(_all_items)
        ]


def _trim_history() -> None:
    """Keep only the last MAX_HISTORY completed items; always keep active ones.

    Must be called with _lock held.
    """
    completed = [i for i in _all_items if i["status"] in ("done", "failed")]
    excess = len(completed) - MAX_HISTORY
    if excess > 0:
        to_remove = set(id(c) for c in completed[:excess])
        _all_items[:] = [i for i in _all_items if id(i) not in to_remove]


def _send_dicom(item: dict) -> None:
    """Send a single DICOM file via C-STORE. Updates item status in place."""
    try:
        dataset = pydicom.dcmread(io.BytesIO(item["data"]))
    except Exception as exc:
        item["status"] = "failed"
        item["error"] = f"Cannot parse DICOM: {exc}"
        logger.warning("Failed to parse DICOM %s: %s", item["filename"], exc)
        return

    ae = AE(ae_title="PACS_SIM")
    # Request all common storage presentation contexts.
    for sop_class in _STORAGE_CLASSES:
        ae.add_requested_context(sop_class)
    # Also request the SOP class from the file itself.
    sop_uid = getattr(dataset, "SOPClassUID", None)
    if sop_uid:
        ae.add_requested_context(str(sop_uid))

    assoc = ae.associate(
        config.DICOM_SCP_HOST,
        config.DICOM_SCP_PORT,
        ae_title=config.DICOM_AE_TITLE,
    )
    if not assoc.is_established:
        item["status"] = "failed"
        item["error"] = (
            f"Could not connect to {config.DICOM_SCP_HOST}:{config.DICOM_SCP_PORT} "
            f"(AE title: {config.DICOM_AE_TITLE})"
        )
        logger.warning("C-STORE association failed for %s", item["filename"])
        return

    try:
        status = assoc.send_c_store(dataset)
        if status and status.Status == 0x0000:
            item["status"] = "done"
            logger.info("C-STORE success: %s", item["filename"])
        else:
            code = status.Status if status else "no status"
            item["status"] = "failed"
            item["error"] = f"C-STORE returned status 0x{code:04X}" if isinstance(code, int) else str(code)
            logger.warning("C-STORE non-success for %s: %s", item["filename"], item["error"])
    except Exception as exc:
        item["status"] = "failed"
        item["error"] = str(exc)
        logger.exception("C-STORE error for %s", item["filename"])
    finally:
        assoc.release()


def _worker() -> None:
    """Drain the pending queue one item at a time."""
    while True:
        item = None
        with _lock:
            if _pending:
                item = _pending.popleft()
                item["status"] = "sending"

        if item is None:
            time.sleep(0.5)
            continue

        logger.debug("Sending %s", item["filename"])
        try:
            _send_dicom(item)
        except Exception:
            item["status"] = "failed"
            item["error"] = "Unexpected worker error — see logs"
            logger.exception("Unexpected error sending %s", item["filename"])


# Start the background worker thread once at module import.
_worker_thread = threading.Thread(target=_worker, daemon=True, name="dicom-send-worker")
_worker_thread.start()
