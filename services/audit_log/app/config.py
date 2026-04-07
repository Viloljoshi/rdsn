"""Audit Log Service settings."""

from shared.settings import BaseAppSettings


class AuditSettings(BaseAppSettings):
    service_name: str = "audit-log"
    # PostgreSQL connection to db-audit
    database_url: str
