"""Anonymisation profile selection for the edge.

v1 defaults to Strict (Safe Harbor): all PHI tags removed, all private tags removed,
no date offset. The edge may cache org profiles fetched from central's /edge/config,
but falls back to Strict whenever a profile is unavailable — never failing open.
"""


def default_profile() -> tuple[dict[str, str], str | None]:
    """Return (tag_actions, base_profile) for Strict Safe Harbor.

    Empty tag_actions → every PHI tag defaults to 'remove'; base_profile None →
    private tags are stripped. This is the contract shared.anonymise expects.
    """
    return {}, None
