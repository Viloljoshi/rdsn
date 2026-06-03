"""Canonical study pipeline status enum.

All services import from here — never use bare strings for status values.
The values must match the CHECK constraint in infra/postgres/ledger/init/01_schema.sql.

Pipeline order (existing path):
    receiving → received → anonymising → anonymised → delivered → restoring → restored

AI routing branch (post-anonymised):
    anonymised → pending_review → forwarding → forwarded → results_received
                                                                      → reidentifying → ai_completed
    pending_review → blocked  (admin rejected)
    forwarding → forwarding_failed  (retries exhausted)
"""

from enum import Enum

_TERMINAL_STATUSES = frozenset(
    {"restored", "ai_completed", "blocked", "forwarding_failed", "ai_result_delivered", "ai_result_failed"}
)


class StudyStatus(str, Enum):
    """Study pipeline status.

    Inherits from str so values serialise cleanly to JSON and PostgreSQL TEXT
    without calling .value (e.g. json.dumps(StudyStatus.received) == '"received"').
    """

    # Existing linear pipeline
    receiving = "receiving"
    received = "received"
    anonymising = "anonymising"
    anonymised = "anonymised"
    delivered = "delivered"
    restoring = "restoring"
    restored = "restored"

    # AI routing branch (R22a)
    pending_review = "pending_review"
    blocked = "blocked"
    forwarding = "forwarding"
    forwarded = "forwarded"
    results_received = "results_received"
    reidentifying = "reidentifying"
    ai_completed = "ai_completed"
    forwarding_failed = "forwarding_failed"

    # AI result delivery branch
    ai_result_received = "ai_result_received"
    ai_result_available = "ai_result_available"
    ai_result_delivered = "ai_result_delivered"
    ai_result_failed = "ai_result_failed"

    @property
    def is_terminal(self) -> bool:
        """True for states from which no further transitions occur."""
        return self.value in _TERMINAL_STATUSES
