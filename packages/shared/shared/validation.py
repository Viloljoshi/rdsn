"""PS3.15 PHI presence checker.

The implementation moved to ``radiantshield_anonymiser`` (tags + validation) —
the single audited copy shared by the platform and the hospital-edge CLI. This
module re-exports it for backward compatibility (e.g.
``from shared.validation import assess_phi_tags, _VR_DUMMY_VALUES``). New code
should import from ``radiantshield_anonymiser`` directly.
"""

from radiantshield_anonymiser.tags import (  # noqa: F401
    _KNOWN_DUMMY_STRINGS,
    _PS315_REMOVE_TAGS,
    _VR_DUMMY_VALUES,
    _is_dummy_value,
)
from radiantshield_anonymiser.validation import (  # noqa: F401
    AssessmentResult,
    assess_phi_tags,
)

__all__ = [
    "assess_phi_tags",
    "AssessmentResult",
    "_VR_DUMMY_VALUES",
    "_PS315_REMOVE_TAGS",
    "_is_dummy_value",
    "_KNOWN_DUMMY_STRINGS",
]
