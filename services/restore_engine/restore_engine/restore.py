"""PHI re-injection into processed DICOM files.

restore_phi(processed_bytes, phi_tags) reads a pydicom Dataset from the
processed DICOM bytes, re-injects the original PHI tag values, and returns
the result as bytes.

restore_phi_zip(zip_bytes, phi_tags) unpacks a ZIP archive of anonymised
DICOM files, re-injects PHI into each, and returns a list of
(entry_name, restored_bytes) pairs for all files that succeeded.

phi_tags is a dict of DICOM keyword → string value, as returned by the
Secure Ledger (e.g. {"PatientName": "Smith^John", "PatientID": "MRN-12345"}).
"""

import io
import logging
import pathlib
import zipfile

import pydicom

logger = logging.getLogger(__name__)


def restore_phi(processed_bytes: bytes, phi_tags: dict) -> bytes:
    """Re-inject original PHI tags into a processed DICOM file.

    Tags present in phi_tags are set on the dataset. Tags missing from
    phi_tags are left as-is (not added, not removed). Tags whose keyword
    is not a valid DICOM attribute are silently skipped to avoid crashing
    on unexpected dict keys.

    Args:
        processed_bytes: Raw bytes of the processed (anonymised) DICOM file.
        phi_tags: Dict of DICOM keyword → value strings, as returned by the
                  Secure Ledger decrypt endpoint.

    Returns:
        Raw bytes of the restored DICOM file with PHI re-injected.

    Raises:
        pydicom.errors.InvalidDicomError: If processed_bytes is not valid DICOM.
    """
    ds = pydicom.dcmread(io.BytesIO(processed_bytes))

    for keyword, value in phi_tags.items():
        try:
            setattr(ds, keyword, value)
        except (AttributeError, TypeError):
            # Unknown DICOM keyword or type-mismatched value — skip gracefully
            pass

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def restore_phi_zip(
    zip_bytes: bytes,
    phi_tags: dict,
) -> list[tuple[str, bytes]]:
    """Unpack a ZIP of anonymised DICOM files and re-inject PHI into each.

    Security: entry names are sanitised with pathlib.Path(...).name so that
    path-traversal entries (e.g. ``../../evil.dcm``) are reduced to their
    basename only. Directory entries (empty name after sanitisation) are
    skipped silently.

    On a per-file failure (corrupt DICOM, bad PHI injection), the error is
    logged and that file is skipped. Processing continues for remaining files.

    Args:
        zip_bytes: Raw bytes of the ZIP archive as fetched from MinIO.
        phi_tags: Dict of DICOM keyword → value strings.

    Returns:
        List of (entry_name, restored_bytes) for every file that succeeded.
        May be empty if the ZIP was empty or all files failed.
    """
    results: list[tuple[str, bytes]] = []

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        entries = zf.namelist()

        if not entries:
            logger.warning("restore_phi_zip: ZIP archive contains no entries")
            return results

        for entry in entries:
            # Security: strip path components to prevent directory traversal
            entry_name = pathlib.Path(entry).name
            if not entry_name:
                # Directory entry or path-only entry — skip silently
                logger.debug("restore_phi_zip: skipping directory entry %r", entry)
                continue

            try:
                raw_bytes = zf.read(entry)
                restored_bytes = restore_phi(raw_bytes, phi_tags)
                results.append((entry_name, restored_bytes))
                logger.debug("restore_phi_zip: restored entry %r → %s", entry, entry_name)
            except Exception:
                logger.error(
                    "restore_phi_zip: failed to restore entry %r — skipping",
                    entry,
                    exc_info=True,
                )

    return results
