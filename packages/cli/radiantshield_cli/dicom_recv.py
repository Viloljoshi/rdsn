"""C-STORE SCP listener for the resident agent (plan §5.1).

Catches studies the hospital PACS pushes to the edge and hands them to a
callback. To preserve the **one-association-per-study** relay pattern, instances
are buffered per association and flushed on ``EVT_RELEASED`` (mirrors how
``dicom_scp`` groups a study before enqueuing).
"""

from __future__ import annotations

import logging
import threading
from typing import Callable

import pydicom
from pynetdicom import AE, AllStoragePresentationContexts, evt
from pynetdicom.sop_class import Verification

logger = logging.getLogger(__name__)

# Callback receives the list of received datasets for one association and the
# requesting AE title.
ReleaseCallback = Callable[[list[pydicom.Dataset], str | None], None]


class StoreSCP:
    """Non-blocking C-STORE SCP that buffers per association and flushes on release."""

    def __init__(self, *, port: int, ae_title: str, on_release: ReleaseCallback) -> None:
        self.port = port
        self.ae_title = ae_title
        self._on_release = on_release
        self._server = None
        # assoc id → list[Dataset]
        self._buffers: dict[int, list[pydicom.Dataset]] = {}
        self._lock = threading.Lock()

    def _handle_store(self, event) -> int:
        ds = event.dataset
        ds.file_meta = event.file_meta
        assoc_id = id(event.assoc)
        with self._lock:
            self._buffers.setdefault(assoc_id, []).append(ds)
        return 0x0000  # Success

    def _handle_released(self, event) -> None:
        assoc_id = id(event.assoc)
        with self._lock:
            datasets = self._buffers.pop(assoc_id, [])
        if not datasets:
            return
        try:
            source_ae = getattr(event.assoc.requestor, "ae_title", "")
            source_ae = source_ae.strip() if isinstance(source_ae, str) else (
                source_ae.decode().strip() if source_ae else None
            )
        except Exception:  # noqa: BLE001
            source_ae = None
        try:
            self._on_release(datasets, source_ae or None)
        except Exception:  # noqa: BLE001
            logger.exception("on_release callback failed for %d instance(s)", len(datasets))

    def start(self) -> None:
        ae = AE(ae_title=self.ae_title)
        ae.supported_contexts = AllStoragePresentationContexts
        # Also accept C-ECHO so PACS "Verify"/connectivity checks succeed
        # (pynetdicom answers Verification automatically with Success).
        ae.add_supported_context(Verification)
        self._server = ae.start_server(
            ("0.0.0.0", self.port),
            block=False,
            evt_handlers=[
                (evt.EVT_C_STORE, self._handle_store),
                (evt.EVT_RELEASED, self._handle_released),
            ],
        )
        logger.info("Edge SCP listening on 0.0.0.0:%d (AE: %s)", self.port, self.ae_title)

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server = None
