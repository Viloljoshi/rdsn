"""DICOM SCP service settings."""

from shared.settings import BaseAppSettings


class DicomScpSettings(BaseAppSettings):
    """DICOM SCP configuration.

    All MINIO_* and DATABASE_URL values must be provided via environment variables.
    See .env.example for the expected variable names.
    """

    service_name: str = "dicom-scp"

    # DICOM network
    dicom_port: int = 11112
    dicom_ae_title: str = "DICOM_SCP"

    # Demo org — must match org_id embedded in JWT claims and DICOM job payloads.
    org_id: str = "demo-org"

    # File size guard — reject DICOM files larger than this before writing to MinIO.
    # pynetdicom has already buffered the file in memory by the time the handler
    # fires, so this does not prevent memory usage — it prevents oversized MinIO writes.
    dicom_max_file_mb: int = 500

    # MinIO
    minio_endpoint: str = "minio:9000"
    minio_access_key: str
    minio_secret_key: str
    minio_secure: bool = False

    # Valkey / Redis — format: redis://:PASSWORD@host:port/db
    # No default — service refuses to start if REDIS_URL is not set.
    # Password must be alphanumeric only (no /+=$@! — see .env.example note).
    redis_url: str

    # PostgreSQL — format: postgresql://user:pass@host/db
    database_url: str

    # Timer fallback — background thread that queues 'receiving' studies idle
    # for longer than completion_timer_idle_threshold_minutes.
    completion_timer_interval_seconds: int = 60
    completion_timer_idle_threshold_minutes: int = 5

    # Internal URL of the audit log service.
    audit_log_url: str = "http://audit-log:8005"

    # Minimum number of files required to enqueue on EVT_ABORTED.
    # Aborted associations with fewer files are not queued (likely connection probes).
    min_files_for_enqueue_on_abort: int = 1

    @property
    def max_file_bytes(self) -> int:
        return self.dicom_max_file_mb * 1024 * 1024
