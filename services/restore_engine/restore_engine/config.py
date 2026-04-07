"""Restore Engine settings."""

from shared.settings import BaseAppSettings


class RestoreEngineSettings(BaseAppSettings):
    service_name: str = "restore-engine"
    org_id: str = "demo-org"
    secure_ledger_url: str = "http://secure-ledger:8004"
    audit_log_url: str = "http://audit-log:8005"
    minio_endpoint: str = "minio:9000"
    minio_access_key: str
    minio_secret_key: str
    minio_secure: bool = False
    redis_url: str
    database_url: str
    blmove_timeout: int = 0
    metrics_port: int = 8003
