"""Auth service settings.

Demo-scoped: two hardcoded users whose password hashes are read from env vars.
No database — users are in-memory dicts derived from settings.

Password hash generation (run once, store in .env):
    python -c "from pwdlib import PasswordHash; ph = PasswordHash.recommended(); print(ph.hash('your_password'))"
"""

from pydantic import model_validator

from shared.settings import BaseAppSettings


class AuthSettings(BaseAppSettings):
    """Auth service configuration."""

    service_name: str = "auth"

    # HS256 signing key — must be exactly the same value in the gateway.
    # Generate: openssl rand -hex 32
    # No default — service refuses to start if JWT_SECRET is not set.
    jwt_secret: str

    # JWT lifetime in minutes. Re-login on expiry (no refresh for demo).
    token_expire_minutes: int = 60

    # Demo org — must match org_id embedded in JWT claims and DICOM SCP config.
    demo_org_id: str = "demo-org"

    # Password hashes — generate with pwdlib.PasswordHash.recommended().hash(password)
    auth_admin_password_hash: str = ""
    auth_readonly_password_hash: str = ""

    @model_validator(mode="after")
    def _require_password_hashes(self) -> "AuthSettings":
        """Reject empty hashes at startup — empty string is an invalid hash that
        causes pwdlib to raise or behave unpredictably depending on version."""
        if not self.auth_admin_password_hash:
            raise ValueError(
                "AUTH_ADMIN_PASSWORD_HASH is not set. "
                "Generate with: python -c \"from pwdlib import PasswordHash; "
                "print(PasswordHash.recommended().hash('your_password'))\""
            )
        if not self.auth_readonly_password_hash:
            raise ValueError(
                "AUTH_READONLY_PASSWORD_HASH is not set. "
                "Generate with: python -c \"from pwdlib import PasswordHash; "
                "print(PasswordHash.recommended().hash('your_password'))\""
            )
        return self
