"""RadiantShield DICOM anonymisation core — the single audited copy.

Pure (pydicom + cryptography only): no DB, no network, no FastAPI/settings. Used
by both the platform's anon_engine and the hospital-edge CLI so anonymisation
logic, the PS3.15 tag set, and the crypto live in exactly one place.

Public API:
    anonymise(raw_bytes, alias_patient_id, alias_study_uid, profile_config=,
              base_profile=, date_offset_days=) -> (anon_bytes, phi_dict)
    extract_phi(ds) -> dict[str, str]
    validate_phi_removed(anon_bytes) -> list[str]
    assess_phi_tags(dcm_bytes, strict=) -> AssessmentResult
    encrypt_phi(plaintext, key) -> (ciphertext, nonce)
    decrypt_phi(ciphertext, nonce, key) -> plaintext
    compute_manifest_hash(pairs) -> str
"""

from .anonymise import anonymise, compliance_codes, compliance_meaning, extract_phi
from .crypto import decrypt_phi, encrypt_phi
from .detect import (
    DatasetVerdict,
    ValueVerdict,
    classify_dataset,
    score_value,
)
from .manifest import compute_manifest_hash
from .reidentify import reidentify_dicom
from .tags import _PHI_TAGS, _PS315_REMOVE_TAGS, _VR_DUMMY_VALUES
from .validation import AssessmentResult, assess_phi_tags, validate_phi_removed

__all__ = [
    "anonymise",
    "compliance_codes",
    "compliance_meaning",
    "extract_phi",
    "reidentify_dicom",
    "validate_phi_removed",
    "assess_phi_tags",
    "AssessmentResult",
    "classify_dataset",
    "score_value",
    "DatasetVerdict",
    "ValueVerdict",
    "encrypt_phi",
    "decrypt_phi",
    "compute_manifest_hash",
    "_PHI_TAGS",
    "_PS315_REMOVE_TAGS",
    "_VR_DUMMY_VALUES",
]

__version__ = "0.1.0"
