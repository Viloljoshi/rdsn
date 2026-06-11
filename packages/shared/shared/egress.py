"""Protocol-specific egress functions for sending DICOM files to remote nodes.

Two protocols are supported:
    dicomweb — HTTPS POST multipart/related (STOW-RS) to a DICOMweb endpoint
    cstore    — DICOM C-STORE SCU push to a remote PACS AE

Each function accepts the raw bytes of all files plus the destination details and
raises on failure so the caller can handle retries.

This is the single source of truth for DICOM egress. It is used by:
    - forward_engine — forwarding anonymised studies to AI vendors
    - dicom_scp deliver worker — direct delivery to a hospital PACS
    - result_engine — returning re-identified AI results to a hospital PACS
"""

import io
import logging
import uuid

import pydicom

# Treat malformed private tags (odd byte length) as Unknown VR instead of raising
# BytesLengthException — some scanner vendors embed non-standard private elements
# that pydicom cannot parse strictly (e.g. GE tag 0009,109D).
pydicom.config.convert_wrong_length_to_UN = True

import requests  # noqa: E402
from pynetdicom import AE  # noqa: E402
from pynetdicom.sop_class import Verification  # noqa: E402

logger = logging.getLogger(__name__)

# Maximum time (seconds) to wait for a connection or response from the remote node.
_HTTP_TIMEOUT = 60
# Network timeout for pynetdicom associations (seconds).
_DICOM_NETWORK_TIMEOUT = 30


# ── DICOMweb STOW-RS ──────────────────────────────────────────────────────────


def send_dicomweb(
    files: list[bytes],
    endpoint_url: str,
    credentials: str | None,
) -> None:
    """Send DICOM files to a remote node via DICOMweb STOW-RS.

    Performs a single HTTPS POST multipart/related to {endpoint_url}/studies.
    Each file occupies one MIME part with Content-Type: application/dicom.

    Args:
        files: List of raw DICOM file bytes to send.
        endpoint_url: Base URL of the DICOMweb endpoint (no trailing slash).
        credentials: Bearer token or API key; sent as ``Authorization: Bearer``.

    Raises:
        requests.HTTPError: On non-2xx response from the remote node.
        requests.RequestException: On connection error, timeout, etc.
    """
    boundary = uuid.uuid4().hex
    body_parts: list[bytes] = []

    for raw in files:
        part = (
            f"--{boundary}\r\n"
            f"Content-Type: application/dicom\r\n"
            f"\r\n"
        ).encode() + raw + b"\r\n"
        body_parts.append(part)

    body = b"".join(body_parts) + f"--{boundary}--\r\n".encode()
    content_type = f'multipart/related; type="application/dicom"; boundary={boundary}'

    headers: dict[str, str] = {"Content-Type": content_type}
    if credentials:
        headers["Authorization"] = f"Bearer {credentials}"

    stow_url = endpoint_url.rstrip("/") + "/studies"
    logger.info("STOW-RS POST to %s (%d files, %d bytes)", stow_url, len(files), len(body))

    resp = requests.post(stow_url, data=body, headers=headers, timeout=_HTTP_TIMEOUT)
    resp.raise_for_status()
    logger.info("STOW-RS success: HTTP %d from %s", resp.status_code, stow_url)


# ── C-STORE SCU ───────────────────────────────────────────────────────────────


def send_cstore(
    files: list[bytes],
    ae_title: str,
    host: str,
    port: int,
    calling_ae_title: str | None = None,
) -> None:
    """Send DICOM files to a remote PACS via C-STORE SCU.

    Opens one DICOM association for the entire batch and sends each file via
    C-STORE. Raises on association failure or C-STORE error.

    Args:
        files: List of raw DICOM file bytes to send.
        ae_title: Called AE title of the remote PACS.
        host: Hostname or IP of the remote PACS.
        port: Port of the remote PACS.
        calling_ae_title: AE title this SCU advertises. When None, pynetdicom's
            default calling AE title is used. Hospital PACS often allowlist by
            calling AE title, so the deliver worker passes its configured value.

    Raises:
        RuntimeError: If the association cannot be established or a C-STORE fails.
    """
    ae = AE(ae_title=calling_ae_title) if calling_ae_title else AE()
    ae.network_timeout = _DICOM_NETWORK_TIMEOUT
    ae.add_requested_context(Verification)

    # Pre-load datasets to discover SOP classes and add presentation contexts.
    # Deduplicate by (SOP class, transfer syntax) to avoid hitting the 128-context
    # DICOM limit when a study has many files with the same SOP class.
    datasets: list[pydicom.Dataset] = []
    _added_sop: set[str] = set()
    _added_exact: set[tuple[str, str]] = set()
    for raw in files:
        try:
            ds = pydicom.dcmread(io.BytesIO(raw))
            if hasattr(ds, "SOPClassUID"):
                sop_str = str(ds.SOPClassUID)
                if sop_str not in _added_sop:
                    ae.add_requested_context(sop_str)
                    _added_sop.add(sop_str)
                # Also add a context for the file's exact transfer syntax so the
                # SCP can accept it even if it prefers a different TS for the SOP.
                file_ts = getattr(getattr(ds, "file_meta", None), "TransferSyntaxUID", None)
                if file_ts:
                    key = (sop_str, str(file_ts))
                    if key not in _added_exact:
                        try:
                            ae.add_requested_context(sop_str, [str(file_ts)])
                        except ValueError:
                            pass  # 128-context limit hit; skip
                        _added_exact.add(key)
            datasets.append(ds)
        except Exception:
            logger.exception("C-STORE egress: skipping unparseable DICOM file")

    if not datasets:
        raise RuntimeError("C-STORE egress: no valid DICOM datasets to send")

    # network_timeout is an AE attribute (set above), NOT an associate() kwarg —
    # pynetdicom's AE.associate() rejects it with a TypeError.
    assoc = ae.associate(host, port, ae_title=ae_title)
    if not assoc.is_established:
        raise RuntimeError(
            f"C-STORE egress: could not establish association to {ae_title}@{host}:{port}"
        )

    try:
        for ds in datasets:
            status = assoc.send_c_store(ds)
            if status is None:
                raise RuntimeError(
                    f"C-STORE egress: send_c_store returned None (connection lost) "
                    f"for {getattr(ds, 'SOPInstanceUID', '<unknown>')}"
                )
            status_code = getattr(status, "Status", None)
            if status_code != 0x0000:
                raise RuntimeError(
                    f"C-STORE egress: non-success status 0x{status_code:04X} for "
                    f"{getattr(ds, 'SOPInstanceUID', '<unknown>')}"
                )
            logger.debug("C-STORE success: %s", getattr(ds, "SOPInstanceUID", "<unknown>"))
    finally:
        try:
            assoc.release()
        except Exception:
            logger.exception("C-STORE egress: error releasing association")

    logger.info("C-STORE success: sent %d files to %s@%s:%d", len(datasets), ae_title, host, port)
