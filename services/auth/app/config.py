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

    # Alias-ledger DB DSN — holds the `users` table. Plain postgresql:// (NOT
    # postgresql+asyncpg://). Same database the gateway connects to.
    database_url: str = "postgresql://ledger_user:ledger_password_changeme@db-ledger/alias_ledger"

    # ── Invite email delivery ──
    # Defaults target the Mailpit dev mailbox (no auth). Override for real SMTP.
    smtp_host: str = "mailpit"
    smtp_port: int = 1025
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "RadiantShield <no-reply@radiantshield.local>"
    # Base URL of the dashboard — used to build the invite acceptance link.
    dashboard_base_url: str = "http://localhost:3001"
    # How long an invite token stays valid.
    invite_ttl_hours: int = 168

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
