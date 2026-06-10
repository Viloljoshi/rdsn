"""Re-export shim — the anonymisation implementation now lives in `shared`.

The PS3.15 anonymisation logic moved to `shared.anonymise` so the edge runtime
(and any other service) can import it without depending on the `anon_engine`
service package. This shim preserves the existing `anon_engine.anonymise`
import path; existing callers and tests are unaffected.

See `packages/shared/shared/anonymise.py` for the implementation and
`packages/shared/tests/test_anonymise.py` for the canonical test suite.
"""

from shared.anonymise import (  # noqa: F401  (re-export)
    _PHI_TAGS,
    _PRIVATE_BLOCK_CREATOR,
    _apply_date_offset,
    _apply_replace,
    _determine_compliance_codes,
    _make_action_callback,
    _offset_da,
    _offset_dt,
    anonymise,
    extract_phi,
)

__all__ = [
    "anonymise",
    "extract_phi",
    "_PHI_TAGS",
    "_PRIVATE_BLOCK_CREATOR",
    "_determine_compliance_codes",
    "_make_action_callback",
    "_apply_replace",
    "_apply_date_offset",
    "_offset_da",
    "_offset_dt",
]
