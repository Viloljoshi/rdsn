"""C-STORE SCU + C-ECHO — the edge's outbound DICOM transport.

``send_datasets`` opens a **single association per study** (all SOP instances on
one association — the established ``pacs_simulator``/``deliver.py`` pattern) and
streams them to a remote SCP. Used both to import into the platform's
``DICOM_SCP`` and to relay/export to the hospital PACS.

``c_echo`` powers ``rs doctor`` connectivity checks.
"""

from __future__ import annotations

import io
import logging
import socket
from dataclasses import dataclass

import pydicom
from pynetdicom import AE
from pynetdicom.sop_class import Verification

from .constants import TRANSFER_SYNTAXES

logger = logging.getLogger(__name__)

_NETWORK_TIMEOUT = 30


def tcp_reachable(host: str, port: int, timeout: float = 3.0) -> bool:
    """Plain TCP-connect probe — True if the port accepts a connection.

    Used as a fast pre-check and as a fallback when C-ECHO is rejected by
    storage-only SCPs (AI vendors / some PACS) that don't support Verification.
    """
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


@dataclass(slots=True)
class SendResult:
    ok: bool
    files_sent: int
    files_total: int
    error: str | None = None


def _read(dataset_or_bytes: pydicom.Dataset | bytes, *, header_only: bool = False) -> pydicom.Dataset:
    if isinstance(dataset_or_bytes, pydicom.Dataset):
        return dataset_or_bytes
    return pydicom.dcmread(io.BytesIO(dataset_or_bytes), stop_before_pixels=header_only)


def _build_ae(datasets: list[pydicom.Dataset], calling_ae: str) -> AE:
    """Add a presentation context per (SOP class, transfer syntax) seen, capped
    well under the 128-context DICOM limit by de-duplicating."""
    ae = AE(ae_title=calling_ae)
    ae.network_timeout = _NETWORK_TIMEOUT
    added_standard: set[str] = set()
    added_exact: set[tuple[str, str]] = set()
    for ds in datasets:
        sop = getattr(ds, "SOPClassUID", None)
        if not sop:
            continue
        sop = str(sop)
        if sop not in added_standard:
            ae.add_requested_context(sop, list(TRANSFER_SYNTAXES))
            added_standard.add(sop)
        file_ts = getattr(getattr(ds, "file_meta", None), "TransferSyntaxUID", None)
        if file_ts:
            key = (sop, str(file_ts))
            if key not in added_exact and len(added_exact) + len(added_standard) < 120:
                ae.add_requested_context(sop, [str(file_ts)])
                added_exact.add(key)
    return ae


def send_datasets(
    datasets: list[pydicom.Dataset | bytes],
    *,
    host: str,
    port: int,
    called_ae: str,
    calling_ae: str,
) -> SendResult:
    """C-STORE every dataset to ``called_ae@host:port`` in one association.

    Returns a :class:`SendResult`; never raises for protocol/parse errors — a
    single bad instance is reported, not propagated, so a bulk run continues.
    """
    parsed: list[pydicom.Dataset] = []
    for d in datasets:
        try:
            parsed.append(_read(d))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Skipping unparseable DICOM: %s", exc)
    total = len(parsed)
    if total == 0:
        return SendResult(ok=False, files_sent=0, files_total=0, error="No parseable DICOM instances")

    ae = _build_ae(parsed, calling_ae)
    try:
        assoc = ae.associate(host, port, ae_title=called_ae)
    except Exception as exc:  # noqa: BLE001
        return SendResult(ok=False, files_sent=0, files_total=total, error=f"Associate raised: {exc}")

    if not assoc.is_established:
        return SendResult(
            ok=False,
            files_sent=0,
            files_total=total,
            error=f"Could not associate with {called_ae}@{host}:{port}",
        )

    sent = 0
    error: str | None = None
    try:
        for idx, ds in enumerate(parsed):
            status = assoc.send_c_store(ds)
            code = getattr(status, "Status", None)
            if status is None or code != 0x0000:
                error = (
                    f"C-STORE failed on instance {idx + 1}/{total}: "
                    + (f"status 0x{code:04X}" if isinstance(code, int) else "no status (connection lost)")
                )
                break
            sent += 1
    finally:
        try:
            assoc.release()
        except Exception:  # noqa: BLE001
            logger.debug("assoc.release() raised — ignoring", exc_info=True)

    return SendResult(ok=(error is None and sent == total), files_sent=sent, files_total=total, error=error)


def c_echo(*, host: str, port: int, called_ae: str, calling_ae: str) -> tuple[bool, str]:
    """C-ECHO (verification) probe. Returns ``(ok, detail)`` for ``rs doctor``.

    Fails fast (≈3s) when the host is unreachable instead of hanging on the
    association timeout.
    """
    if not tcp_reachable(host, port, timeout=3.0):
        return False, f"{called_ae}@{host}:{port} unreachable (no TCP connect)"
    ae = AE(ae_title=calling_ae)
    ae.network_timeout = 8
    ae.acse_timeout = 8
    ae.add_requested_context(Verification)
    try:
        assoc = ae.associate(host, port, ae_title=called_ae)
    except Exception as exc:  # noqa: BLE001
        return False, f"associate raised: {exc}"
    if not assoc.is_established:
        return False, f"could not associate with {called_ae}@{host}:{port}"
    try:
        status = assoc.send_c_echo()
        code = getattr(status, "Status", None)
        if code == 0x0000:
            return True, f"{called_ae}@{host}:{port} responded"
        return False, f"C-ECHO status {code!r}"
    finally:
        try:
            assoc.release()
        except Exception:  # noqa: BLE001
            pass
