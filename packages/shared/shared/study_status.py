"""Canonical study pipeline status enum.

All services import from here — never use bare strings for status values.
The values must match the CHECK constraint in infra/postgres/ledger/init/01_schema.sql.

Pipeline order:
    receiving → received → anonymising → anonymised → delivered → restoring → restored
"""

from enum import Enum


class StudyStatus(str, Enum):
    """Study pipeline status.

    Inherits from str so values serialise cleanly to JSON and PostgreSQL TEXT
    without calling .value (e.g. json.dumps(StudyStatus.received) == '"received"').
    """

    receiving = "receiving"
    received = "received"
    anonymising = "anonymising"
    anonymised = "anonymised"
    delivered = "delivered"
    restoring = "restoring"
    restored = "restored"

    @property
    def is_terminal(self) -> bool:
        """True only for the final state. Use this to decide when to stop polling."""
        return self == StudyStatus.restored
