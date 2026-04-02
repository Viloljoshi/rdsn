"""Valkey/Redis queue name constants.

Single source of truth for queue names used across the platform workers.
Import these instead of writing string literals in each service.
"""

ANON_JOBS = "anon_jobs"
ANON_JOBS_PROCESSING = "anon_jobs_processing"

RESTORE_JOBS = "restore_jobs"
RESTORE_JOBS_PROCESSING = "restore_jobs_processing"

DELIVER_JOBS = "deliver_jobs"
DELIVER_JOBS_PROCESSING = "deliver_jobs_processing"

STUDY_STATUS_CHANGED = "study_status_changed"
