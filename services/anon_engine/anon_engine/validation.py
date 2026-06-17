"""PS3.15 post-anonymisation PHI presence checker.

The implementation moved to ``radiantshield_anonymiser.validation`` — the single
audited copy. Re-exported here for backward compatibility
(``from anon_engine.validation import validate_phi_removed, _PS315_REMOVE_TAGS``).
"""

from radiantshield_anonymiser.tags import _PS315_REMOVE_TAGS  # noqa: F401
from radiantshield_anonymiser.validation import validate_phi_removed  # noqa: F401

__all__ = ["validate_phi_removed", "_PS315_REMOVE_TAGS"]
