"""Anonymisation Engine settings."""

from shared.settings import BaseAppSettings


class AnonEngineSettings(BaseAppSettings):
    """Anonymisation Engine configuration.

    All external service URLs and credentials must be provided via environment
    variables. See .env.example for the expected variable names.
    """

    service_name: str = "anon-engine"

    # Demo org — must match org_id used by the DICOM SCP and JWT claims.
    org_id: str = "demo-org"

    # Secure Ledger internal URL — only reachable on the backend network.
    secure_ledger_url: str = "http://secure-ledger:8004"

    # Internal URL of the audit log service.
    audit_log_url: str = "http://audit-log:8005"

    # MinIO object storage
    minio_endpoint: str = "minio:9000"
    minio_access_key: str
    minio_secret_key: str
    minio_secure: bool = False

    # Valkey / Redis — format: redis://:PASSWORD@host:port/db
    # Password must be alphanumeric only (see .env.example note).
    redis_url: str

    # PostgreSQL — format: postgresql://user:pass@host/db
    database_url: str

    # BLMOVE timeout in seconds. 0 = block indefinitely (correct for production).
    # Set to a positive integer in tests if a bounded wait is needed.
    blmove_timeout: int = 0

    # Prometheus metrics HTTP server port.
    metrics_port: int = 8002
