"""Forward Engine settings."""

from shared.settings import BaseAppSettings


class ForwardEngineSettings(BaseAppSettings):
    service_name: str = "forward-engine"
    org_id: str = "demo-org"
    # AES-256-GCM key (base64) matching the gateway CREDENTIALS_ENCRYPTION_KEY
    credentials_encryption_key: str
    audit_log_url: str = "http://audit-log:8005"
    minio_endpoint: str = "minio:9000"
    minio_access_key: str
    minio_secret_key: str
    minio_secure: bool = False
    redis_url: str
    database_url: str
    blmove_timeout: int = 0
    metrics_port: int = 8006
