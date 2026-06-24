"""Forward anonymised studies to the AI vendor (Phase 2, edge-side).

After the edge anonymises a study (PHI stripped, PHI in the local ledger), it
forwards the **anonymised** instances to the configured AI destination — over
C-STORE or DICOMweb STOW-RS. Only PHI-free data leaves; this is the same egress
the platform's ``forward_engine`` did, moved to the edge.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

import httpx
import pydicom

from . import dicom_send
from .config import Config

logger = logging.getLogger(__name__)


def _send_dicomweb(files: list[tuple[str, Path]], endpoint_url: str) -> bool:
    """STOW-RS: one multipart/related POST of all instances to {url}/studies."""
    boundary = uuid.uuid4().hex
    parts = bytearray()
    for _name, path in files:
        parts += f"\r\n--{boundary}\r\nContent-Type: application/dicom\r\n\r\n".encode()
        parts += path.read_bytes()
    parts += f"\r\n--{boundary}--\r\n".encode()
    headers = {
        "Content-Type": f'multipart/related; type="application/dicom"; boundary={boundary}',
        "Accept": "application/dicom+json",
    }
    url = endpoint_url.rstrip("/") + "/studies"
    resp = httpx.post(url, content=bytes(parts), headers=headers, timeout=60.0)
    if resp.status_code >= 300:
        logger.error("STOW-RS to %s failed (%s): %s", url, resp.status_code, resp.text[:200])
        return False
    return True


def forward_to_ai(cfg: Config, files: list[tuple[str, Path]]) -> bool:
    """Forward anonymised instances to the AI destination per ``cfg.ai_transport``.

    Returns True on success, False on failure; ``"none"`` is a no-op (True).
    """
    if cfg.ai_transport == "none" or not files:
        return True

    if cfg.ai_transport == "stow":
        if not cfg.ai_dest_url:
            logger.error("ai_transport=stow but ai_dest_url is not configured")
            return False
        return _send_dicomweb(files, cfg.ai_dest_url)

    if cfg.ai_transport == "cstore":
        if not (cfg.ai_dest_ae and cfg.ai_dest_host and cfg.ai_dest_port):
            logger.error("ai_transport=cstore but ai_dest_ae/host/port not configured")
            return False
        datasets = [pydicom.dcmread(str(path)) for _n, path in files]
        res = dicom_send.send_datasets(
            datasets, host=cfg.ai_dest_host, port=cfg.ai_dest_port,
            called_ae=cfg.ai_dest_ae, calling_ae=cfg.edge_ae,
        )
        if not res.ok:
            logger.error("C-STORE to AI %s failed: %s", cfg.ai_dest_ae, res.error)
        return res.ok

    logger.error("Unknown ai_transport %r", cfg.ai_transport)
    return False
