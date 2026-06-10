"""Re-export shim — the re-identification implementation now lives in `shared`.

`reidentify_dicom` moved to `shared.reidentify` so the edge runtime can re-identify
AI results locally (against its own vault) using the same logic. This shim preserves
the existing `result_engine.reidentify` import path.

See `packages/shared/shared/reidentify.py` for the implementation and
`packages/shared/tests/test_reidentify.py` for the canonical test suite.
"""

from shared.reidentify import reidentify_dicom  # noqa: F401  (re-export)

__all__ = ["reidentify_dicom"]
