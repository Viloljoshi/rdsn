from shared.settings import BaseAppSettings


class GatewaySettings(BaseAppSettings):
    """Gateway-specific settings.

    database_url: plain postgresql:// DSN — NOT postgresql+asyncpg://.
        The +asyncpg prefix is a SQLAlchemy dialect specifier; asyncpg.connect()
        does not accept it. SQLAlchemy is not in the gateway's Phase 1 deps.
        Revisit if an ORM is introduced in Phase 2.
    """

    service_name: str = "gateway"
    database_url: str = "postgresql://ledger_user:ledger_password_changeme@db-ledger/alias_ledger"
    redis_url: str = "redis://valkey:6379/0"
