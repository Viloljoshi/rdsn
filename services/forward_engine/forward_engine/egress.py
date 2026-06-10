"""Protocol-specific egress functions for forwarding anonymised DICOM files.

The implementation now lives in the shared package (``shared.egress``) so that all
three egress paths — AI-vendor forwarding (here), direct hospital delivery
(dicom_scp deliver worker), and AI-result return (result_engine) — share one
implementation. This module re-exports the shared functions for backward
compatibility with existing imports.

Two protocols are supported:
    dicomweb — HTTPS POST multipart/related (STOW-RS) to a DICOMweb endpoint
    cstore    — DICOM C-STORE SCU push to a remote PACS AE
"""

from shared.egress import send_cstore, send_dicomweb

__all__ = ["send_cstore", "send_dicomweb"]
