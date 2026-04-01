"""PHI re-injection into processed DICOM files.

restore_phi(processed_bytes, phi_tags) reads a pydicom Dataset from the
processed DICOM bytes, re-injects the original PHI tag values, and returns
the result as bytes.

phi_tags is a dict of DICOM keyword → string value, as returned by the
Secure Ledger (e.g. {"PatientName": "Smith^John", "PatientID": "MRN-12345"}).
"""

import io

import pydicom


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
        except AttributeError:
            # Unknown DICOM keyword — skip gracefully
            pass

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()
