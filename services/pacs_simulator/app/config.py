"""PACS Simulator configuration — read from environment variables.

All settings have Docker-appropriate defaults so the container works out of the
box when started with ``docker compose up pacs-simulator``.
"""

import os


def _require(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise ValueError(
            f"{name} environment variable is required but not set. "
            "Add it to your .env file or docker-compose environment section."
        )
    return value


GATEWAY_URL: str = os.environ.get("GATEWAY_URL", "http://gateway:8000")
DICOM_SCP_HOST: str = os.environ.get("DICOM_SCP_HOST", "dicom-scp")
DICOM_SCP_PORT: int = int(os.environ.get("DICOM_SCP_PORT", "11112"))
DICOM_AE_TITLE: str = os.environ.get("DICOM_AE_TITLE", "DICOM_SCP")
ADMIN_USERNAME: str = os.environ.get("ADMIN_USERNAME", "admin")
SCP_PORT: int = int(os.environ.get("PACS_SCP_PORT", "11113"))
SCP_AE_TITLE: str = os.environ.get("PACS_SCP_AE_TITLE", "PACS_SIM")


def get_admin_password() -> str:
    """Return the admin plaintext password, raising if not configured."""
    return _require("ADMIN_PASSWORD")
