"""PHI re-injection into AI result DICOM files.

reidentify_dicom(result_bytes, phi_tags) reads a pydicom Dataset from the
AI result bytes, re-injects the original PHI tag values, and returns the
result as bytes.

phi_tags is a dict of DICOM keyword → string value, as returned by the
Secure Ledger (e.g. {"PatientName": "Smith^John", "PatientID": "MRN-12345"}).
"""

import io
import logging

import pydicom

# Treat malformed private tags (odd byte length) as Unknown VR instead of raising
# BytesLengthException — matches the setting in anon_engine/anonymise.py so the
# same vendor DICOM files that can be anonymised can also be re-identified.
pydicom.config.convert_wrong_length_to_UN = True

logger = logging.getLogger(__name__)


def reidentify_dicom(result_bytes: bytes, phi_tags: dict) -> bytes:
    """Re-inject original PHI tags into an AI result DICOM file.

    Tags present in phi_tags are set on the dataset. Tags missing from
    phi_tags are left as-is. Tags whose keyword is not a valid DICOM
    attribute are silently skipped.

    Args:
        result_bytes: Raw bytes of the AI result DICOM file.
        phi_tags: Dict of DICOM keyword → value strings, as returned by the
                  Secure Ledger decrypt endpoint.

    Returns:
        Raw bytes of the re-identified DICOM file with PHI injected.

    Raises:
        pydicom.errors.InvalidDicomError: If result_bytes is not valid DICOM.
    """
    ds = pydicom.dcmread(io.BytesIO(result_bytes))

    for keyword, value in phi_tags.items():
        try:
            setattr(ds, keyword, value)
        except (AttributeError, TypeError):
            # Unknown DICOM keyword or type-mismatched value — skip gracefully
            logger.debug("reidentify_dicom: skipping unknown keyword %r", keyword)

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()
