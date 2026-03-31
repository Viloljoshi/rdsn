"""Auth service settings.

Demo-scoped: two hardcoded users whose password hashes are read from env vars.
No database — users are in-memory dicts derived from settings.

Password hash generation (run once, store in .env):
    python -c "from pwdlib import PasswordHash; ph = PasswordHash.recommended(); print(ph.hash('your_password'))"
"""

from shared.settings import BaseAppSettings


class AuthSettings(BaseAppSettings):
    """Auth service configuration."""

    service_name: str = "auth"

    # HS256 signing key — must be exactly the same value in the gateway.
    # Generate: openssl rand -hex 32
    jwt_secret: str = "change_me_in_production_use_32_byte_random_hex"

    # JWT lifetime in minutes. Re-login on expiry (no refresh for demo).
    token_expire_minutes: int = 60

    # Demo org — must match org_id embedded in JWT claims and DICOM SCP config.
    demo_org_id: str = "demo-org"

    # Password hashes — generate with pwdlib.PasswordHash.recommended().hash(password)
    auth_admin_password_hash: str = ""
    auth_readonly_password_hash: str = ""
