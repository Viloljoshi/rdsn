"""Protocol-specific egress functions for forwarding anonymised DICOM files.

Three protocols are supported:
    dicomweb — HTTPS POST multipart/related (STOW-RS) to an AI vendor DICOMweb endpoint
    rest      — HTTPS POST with files zipped as application/zip to a REST API endpoint
    cstore    — DICOM C-STORE SCU push to an AI vendor PACS AE

Each function accepts the raw bytes of all anonymised files plus the destination
config dict loaded from the ai_destinations table, and raises on failure so the
caller can handle retries.
"""

import io
import logging
import uuid
import zipfile

import pydicom

# Treat malformed private tags (odd byte length) as Unknown VR instead of raising
# BytesLengthException — some scanner vendors embed non-standard private elements
# that pydicom cannot parse strictly (e.g. GE tag 0009,109D).
pydicom.config.convert_wrong_length_to_UN = True

import requests  # noqa: E402
from pynetdicom import AE  # noqa: E402
from pynetdicom.sop_class import Verification  # noqa: E402

logger = logging.getLogger(__name__)

# Maximum time (seconds) to wait for a connection or response from the AI vendor.
_HTTP_TIMEOUT = 60
# Network timeout for pynetdicom associations (seconds).
_DICOM_NETWORK_TIMEOUT = 30


# ── DICOMweb STOW-RS ──────────────────────────────────────────────────────────


def send_dicomweb(
    files: list[bytes],
    endpoint_url: str,
    credentials: str | None,
) -> None:
    """Send DICOM files to an AI vendor via DICOMweb STOW-RS.

    Performs a single HTTPS POST multipart/related to {endpoint_url}/studies.
    Each file occupies one MIME part with Content-Type: application/dicom.

    Args:
        files: List of raw DICOM file bytes to forward.
        endpoint_url: Base URL of the DICOMweb endpoint (no trailing slash).
        credentials: Bearer token or API key; sent as ``Authorization: Bearer``.

    Raises:
        requests.HTTPError: On non-2xx response from the vendor.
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


# ── REST API upload ───────────────────────────────────────────────────────────


def send_rest(
    files: list[bytes],
    endpoint_url: str,
    credentials: str | None,
) -> None:
    """Send DICOM files to an AI vendor REST API as a ZIP archive.

    Packages all files into a ZIP (using their SOPInstanceUID as filename when
    parseable, or a sequential fallback name) and POSTs to the endpoint.

    Args:
        files: List of raw DICOM file bytes to forward.
        endpoint_url: REST API URL to POST to.
        credentials: Bearer token or API key; sent as ``Authorization: Bearer``.

    Raises:
        requests.HTTPError: On non-2xx response from the vendor.
        requests.RequestException: On connection error, timeout, etc.
    """
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for idx, raw in enumerate(files):
            try:
                ds = pydicom.dcmread(io.BytesIO(raw))
                sop_uid = getattr(ds, "SOPInstanceUID", None)
                filename = f"{sop_uid}.dcm" if sop_uid else f"file_{idx:04d}.dcm"
            except Exception:
                filename = f"file_{idx:04d}.dcm"
            zf.writestr(filename, raw)

    zip_bytes = zip_buf.getvalue()
    headers: dict[str, str] = {"Content-Type": "application/zip"}
    if credentials:
        headers["Authorization"] = f"Bearer {credentials}"

    logger.info("REST POST to %s (%d files, %d bytes ZIP)", endpoint_url, len(files), len(zip_bytes))
    resp = requests.post(endpoint_url, data=zip_bytes, headers=headers, timeout=_HTTP_TIMEOUT)
    resp.raise_for_status()
    logger.info("REST success: HTTP %d from %s", resp.status_code, endpoint_url)


# ── C-STORE SCU ───────────────────────────────────────────────────────────────


def send_cstore(
    files: list[bytes],
    ae_title: str,
    host: str,
    port: int,
) -> None:
    """Send DICOM files to an AI vendor PACS via C-STORE SCU.

    Opens one DICOM association for the entire batch and sends each file via
    C-STORE. Raises on association failure or C-STORE error.

    Args:
        files: List of raw DICOM file bytes to forward.
        ae_title: Called AE title of the remote PACS.
        host: Hostname or IP of the remote PACS.
        port: Port of the remote PACS.

    Raises:
        RuntimeError: If the association cannot be established or a C-STORE fails.
    """
    ae = AE()
    ae.add_requested_context(Verification)

    # Pre-load datasets to discover SOP classes and add presentation contexts
    datasets: list[pydicom.Dataset] = []
    for raw in files:
        try:
            ds = pydicom.dcmread(io.BytesIO(raw))
            if hasattr(ds, "SOPClassUID"):
                ae.add_requested_context(ds.SOPClassUID)
            datasets.append(ds)
        except Exception:
            logger.exception("C-STORE egress: skipping unparseable DICOM file")

    if not datasets:
        raise RuntimeError("C-STORE egress: no valid DICOM datasets to send")

    assoc = ae.associate(host, port, ae_title=ae_title, network_timeout=_DICOM_NETWORK_TIMEOUT)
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
