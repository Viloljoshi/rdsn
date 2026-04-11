"""Anonymization profile loading from the anon_profiles table.

Provides load_profile() which queries the DB by profile ID and returns the
tag_actions dict and base_profile string consumed by anonymise().

Fallback behaviour on any error (profile not found, DB failure) is to return
({}, None), which makes anonymise() behave as Strict Safe Harbor — all _PHI_TAGS
are removed, no dates are shifted, and no private tags are retained. This ensures
anonymization always degrades safely rather than failing open.
"""

import contextlib
import json
import logging

logger = logging.getLogger(__name__)


def load_profile(
    db_factory,
    profile_id: int | None,
) -> tuple[dict[str, str], str | None]:
    """Load an anonymization profile by ID from the anon_profiles table.

    Returns:
        (tag_actions, base_profile) where tag_actions is the JSONB dict mapping
        lowercase hex tag addresses to action strings ('remove', 'keep', 'replace',
        'offset'), and base_profile is one of 'strict', 'ai_friendly', 'research',
        or None.

    Falls back to ({}, None) — Strict behaviour — when:
    - profile_id is None (unrouted study, no profile assigned)
    - profile_id does not match any row (logged as warning)
    - DB error (logged as exception)

    Args:
        db_factory: Zero-arg callable that returns a psycopg2 connection.
        profile_id: anon_profiles.id to load, or None for Strict fallback.
    """
    if profile_id is None:
        return {}, None

    try:
        with contextlib.closing(db_factory()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT tag_actions, base_profile FROM anon_profiles WHERE id = %s",
                    (profile_id,),
                )
                row = cur.fetchone()

        if row is None:
            logger.warning(
                "Profile id=%s not found in anon_profiles — using Strict defaults",
                profile_id,
            )
            return {}, None

        tag_actions, base_profile = row
        # psycopg2 returns JSONB as Python dict; guard against str in case of
        # non-standard driver configuration.
        if isinstance(tag_actions, str):
            tag_actions = json.loads(tag_actions)

        return (tag_actions or {}), base_profile

    except Exception:
        logger.exception(
            "Failed to load profile id=%s from DB — using Strict defaults",
            profile_id,
        )
        return {}, None
