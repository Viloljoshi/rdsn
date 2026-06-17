"""DICOM Safe Harbor anonymisation.

The implementation moved to ``radiantshield_anonymiser.anonymise`` — the single
audited copy shared by this engine and the hospital-edge CLI. This module
re-exports it so existing imports (``from anon_engine.anonymise import anonymise``)
keep working unchanged. New code should import from ``radiantshield_anonymiser``.
"""

from radiantshield_anonymiser.anonymise import (  # noqa: F401
    _PRIVATE_BLOCK_CREATOR,
    _apply_date_offset,
    _apply_replace,
    _determine_compliance_codes,
    _make_action_callback,
    _offset_da,
    _offset_dt,
    _set_compliance_tags,
    anonymise,
    extract_phi,
)
from radiantshield_anonymiser.tags import _PHI_TAGS, _VR_DUMMY_VALUES  # noqa: F401

__all__ = ["anonymise", "extract_phi", "_PHI_TAGS"]
