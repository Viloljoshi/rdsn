from pydantic_settings import BaseSettings, SettingsConfigDict


class BaseAppSettings(BaseSettings):
    """Base settings class for all DICOM Platform services.

    Reads from environment variables and a .env file (if present).
    Subclass this in each service to add service-specific fields.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: str = "development"
    log_level: str = "INFO"
    service_name: str = "dicom-service"
