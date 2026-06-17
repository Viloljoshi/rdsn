"""PHI re-injection into AI result DICOM — the inverse of anonymise().

``reidentify_dicom(result_bytes, phi_tags)`` reads the AI result, re-injects the
original PHI tag values (PatientName/ID, AccessionNumber, …) from the ledger, and
returns the re-identified bytes ready to push back to the hospital PACS. Used at
the edge (results re-identified locally via the local ledger) — the same audited
copy the platform used.
"""

import io
import logging

import pydicom

# Match the anonymise() setting so the same vendor files round-trip cleanly.
pydicom.config.convert_wrong_length_to_UN = True

logger = logging.getLogger(__name__)


def reidentify_dicom(result_bytes: bytes, phi_tags: dict) -> bytes:
    """Re-inject original PHI tags into an AI result DICOM file.

    Tags present in ``phi_tags`` are set on the dataset; missing tags are left
    as-is; invalid keywords/values are skipped. ``None`` values are skipped
    rather than written as the string ``"None"`` into a typed field.

    Args:
        result_bytes: Raw bytes of the AI result DICOM file.
        phi_tags: Dict of DICOM keyword → value strings (from the ledger).

    Returns:
        Raw bytes of the re-identified DICOM file.

    Raises:
        pydicom.errors.InvalidDicomError: If result_bytes is not valid DICOM.
    """
    ds = pydicom.dcmread(io.BytesIO(result_bytes))

    for keyword, value in phi_tags.items():
        if value is None or value == "None":
            logger.debug("reidentify_dicom: skipping None-valued keyword %r", keyword)
            continue
        try:
            setattr(ds, keyword, value)
        except (AttributeError, TypeError, ValueError):
            logger.debug("reidentify_dicom: skipping keyword %r value %r", keyword, value)

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()
