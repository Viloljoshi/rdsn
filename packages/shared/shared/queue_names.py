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

# AI routing pipeline queues (R12-R14, R17)
FORWARD_JOBS = "forward_jobs"
FORWARD_JOBS_PROCESSING = "forward_jobs_processing"

REIDENTIFY_JOBS = "reidentify_jobs"
REIDENTIFY_JOBS_PROCESSING = "reidentify_jobs_processing"

STUDY_STATUS_CHANGED = "study_status_changed"

# AI result ingest pipeline queues
RESULT_INGEST_JOBS = "result_ingest_jobs"
RESULT_INGEST_JOBS_PROCESSING = "result_ingest_jobs_processing"
