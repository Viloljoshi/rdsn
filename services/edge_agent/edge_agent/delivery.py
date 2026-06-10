"""Deliver re-identified AI results to the local hospital PACS.

Thin dispatcher over the shared egress senders (the same implementation the central
platform uses), selecting C-STORE or DICOMweb STOW-RS per edge configuration.
"""

import logging

from shared.egress import send_cstore, send_dicomweb

logger = logging.getLogger(__name__)


def deliver_to_pacs(files: list[bytes], settings) -> None:
    """Deliver re-identified result file(s) to the configured local PACS.

    Raises on failure so the caller can leave the study pollable for retry.
    """
    if settings.local_pacs_protocol == "dicomweb":
        if not settings.local_pacs_url:
            raise RuntimeError("local_pacs_protocol=dicomweb but local_pacs_url is unset")
        send_dicomweb(files, settings.local_pacs_url, None)
    else:
        if not (settings.local_pacs_ae and settings.local_pacs_host and settings.local_pacs_port):
            raise RuntimeError("local PACS C-STORE target (ae/host/port) is not configured")
        send_cstore(
            files,
            settings.local_pacs_ae,
            settings.local_pacs_host,
            int(settings.local_pacs_port),
            calling_ae_title=settings.local_calling_ae,
        )
    logger.info("delivered %d result file(s) to local PACS via %s", len(files), settings.local_pacs_protocol)
