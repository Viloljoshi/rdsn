"""C-STORE SCP listener for the resident agent (plan §5.1).

Catches studies the hospital PACS pushes to the edge and hands them to a
callback. To preserve the **one-association-per-study** relay pattern, instances
are spilled to a per-association temp directory on disk as they arrive and
flushed on ``EVT_RELEASED`` (mirrors how ``dicom_scp`` groups a study before
enqueuing).

Disk-spill design: each received dataset is written to
``<tmp_dir>/{seq:06d}.dcm`` immediately on ``EVT_C_STORE`` instead of being
held as a pydicom Dataset in RAM. For an 8000-file / 4 GB study this keeps
peak RAM at ~1 file at a time (~5 MB) rather than accumulating the entire study
(~10 GB). The temp directory is cleaned up by the callback after processing.
"""

from __future__ import annotations

import io
import logging
import tempfile
import threading
from pathlib import Path
from typing import Callable

import pydicom
from pynetdicom import AE, AllStoragePresentationContexts, evt
from pynetdicom.sop_class import Verification

logger = logging.getLogger(__name__)

# Callback receives the list of spilled .dcm paths for one association,
# the temp directory that owns them (caller must clean it up), and the
# requesting AE title.
ReleaseCallback = Callable[[list[Path], Path, str | None], None]


class StoreSCP:
    """Non-blocking C-STORE SCP that spills instances to disk per association."""

    def __init__(self, *, port: int, ae_title: str, on_release: ReleaseCallback) -> None:
        self.port = port
        self.ae_title = ae_title
        self._on_release = on_release
        self._server = None
        # assoc id → (tmp_dir, seq_counter, list[Path])
        self._buffers: dict[int, tuple[Path, list[int], list[Path]]] = {}
        self._lock = threading.Lock()

    def _handle_store(self, event) -> int:
        ds = event.dataset
        ds.file_meta = event.file_meta
        assoc_id = id(event.assoc)

        with self._lock:
            if assoc_id not in self._buffers:
                tmp_dir = Path(tempfile.mkdtemp(prefix="rs_scp_"))
                self._buffers[assoc_id] = (tmp_dir, [0], [])
            tmp_dir, counter, paths = self._buffers[assoc_id]
            seq = counter[0]
            counter[0] += 1

        dest = tmp_dir / f"{seq:06d}.dcm"
        try:
            buf = io.BytesIO()
            ds.save_as(buf, enforce_file_format=True)
            dest.write_bytes(buf.getvalue())
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not spill received instance %d to disk: %s", seq, exc)
            return 0x0000  # still return Success to the PACS; we log the loss

        with self._lock:
            paths.append(dest)

        return 0x0000  # Success

    def _handle_released(self, event) -> None:
        assoc_id = id(event.assoc)
        with self._lock:
            entry = self._buffers.pop(assoc_id, None)
        if entry is None:
            return
        tmp_dir, _counter, paths = entry
        if not paths:
            _cleanup_dir(tmp_dir)
            return
        try:
            source_ae = getattr(event.assoc.requestor, "ae_title", "")
            source_ae = source_ae.strip() if isinstance(source_ae, str) else (
                source_ae.decode().strip() if source_ae else None
            )
        except Exception:  # noqa: BLE001
            source_ae = None
        try:
            self._on_release(paths, tmp_dir, source_ae or None)
        except Exception:  # noqa: BLE001
            logger.exception("on_release callback failed for %d instance(s)", len(paths))
            _cleanup_dir(tmp_dir)

    def start(self) -> None:
        ae = AE(ae_title=self.ae_title)
        ae.supported_contexts = AllStoragePresentationContexts
        # Also accept C-ECHO so PACS "Verify"/connectivity checks succeed.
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


def _cleanup_dir(path: Path) -> None:
    """Remove a temp directory and all its contents, ignoring errors."""
    import shutil
    try:
        shutil.rmtree(path, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass
