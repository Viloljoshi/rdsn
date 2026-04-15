"""Configuration for the AI vendor simulator."""

import os

SCP_AE_TITLE: str = os.environ.get("SCP_AE_TITLE", "AI_VENDOR")
SCP_PORT: int = int(os.environ.get("SCP_PORT", "11115"))
PLATFORM_SCP_HOST: str = os.environ.get("PLATFORM_SCP_HOST", "dicom-scp")
PLATFORM_SCP_PORT: int = int(os.environ.get("PLATFORM_SCP_PORT", "11112"))
PLATFORM_SCP_AE_TITLE: str = os.environ.get("PLATFORM_SCP_AE_TITLE", "DICOM_SCP")
AI_PROCESSING_DELAY_SECONDS: float = float(
    os.environ.get("AI_PROCESSING_DELAY_SECONDS", "3")
)

HTTP_PORT: int = int(os.environ.get("HTTP_PORT", "3003"))
SCP_AUTOSTART: bool = os.environ.get("AI_VENDOR_SCP_AUTOSTART", "1") == "1"

# DICOM association timeouts (seconds)
NETWORK_TIMEOUT: int = 30
ACSE_TIMEOUT: int = 30
DIMSE_TIMEOUT: int = 30
