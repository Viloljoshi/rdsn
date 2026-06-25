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
# pixel_redact's top level is stdlib-only (heavy ML deps are imported lazily
# inside its functions), so exposing these here does NOT pull PaddleOCR/Presidio
# into the gateway, anon_engine, or the slim CLI binary at import time.
from .pixel_redact import PixelAssessment, RedactionResult, is_available as pixel_redaction_available
from .pixel_redact import is_installed as pixel_redaction_installed
from .pixel_redact import assess_pixel_phi, redact_burned_in_phi
from .pixel_redact import selftest as pixel_redaction_selftest
from .pixel_redact import warmup as pixel_redaction_warmup
from .pixel_redact import is_warm as pixel_redaction_is_warm
from .pixel_redact import warmup_in_progress as pixel_redaction_warmup_in_progress
from .reidentify import reidentify_dicom
from .tags import (
    _PHI_TAGS,
    _PS315_REMOVE_TAGS,
    _VR_DUMMY_VALUES,
    ResolvedAction,
    resolve_effective_actions,
)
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
    "redact_burned_in_phi",
    "assess_pixel_phi",
    "pixel_redaction_available",
    "pixel_redaction_installed",
    "pixel_redaction_selftest",
    "pixel_redaction_warmup",
    "pixel_redaction_is_warm",
    "pixel_redaction_warmup_in_progress",
    "RedactionResult",
    "PixelAssessment",
    "_PHI_TAGS",
    "_PS315_REMOVE_TAGS",
    "_VR_DUMMY_VALUES",
    "ResolvedAction",
    "resolve_effective_actions",
]

__version__ = "0.1.0"
