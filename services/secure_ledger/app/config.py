"""Secure Ledger service settings."""

import base64
import binascii

from pydantic import model_validator

from shared.settings import BaseAppSettings


class LedgerSettings(BaseAppSettings):
    """Secure Ledger configuration.

    DATABASE_URL and at least one LEDGER_ORG_KEY_* must be provided.

    Org key format: base64-encoded 32-byte random value.
    Generate: python -c "import base64, os; print(base64.b64encode(os.urandom(32)).decode())"

    The settings class validates all present org keys at startup so a malformed
    key raises a clear error before any request is served (fail-fast).
    """

    service_name: str = "secure-ledger"

    # PostgreSQL — format: postgresql://user:pass@host/db
    database_url: str  # required — no default

    # Org key for the demo org. Additional orgs follow the same pattern:
    #   LEDGER_ORG_KEY_{ORG_ID_UPPERCASE_WITH_HYPHENS_AS_UNDERSCORES}
    # e.g. org_id="demo-org" → env var LEDGER_ORG_KEY_DEMO_ORG
    ledger_org_key_demo_org: str  # required — no default

    @model_validator(mode="after")
    def _validate_org_keys(self) -> "LedgerSettings":
        """Decode and validate all org keys at startup (fail-fast on wrong length)."""
        for field_name in type(self).model_fields:
            if not field_name.startswith("ledger_org_key_"):
                continue
            value = getattr(self, field_name)
            try:
                key_bytes = base64.b64decode(value, validate=True)
            except binascii.Error as exc:
                env_var = field_name.upper()
                raise ValueError(
                    f"{env_var} is not valid base64. "
                    "Generate with: python -c \"import base64, os; "
                    "print(base64.b64encode(os.urandom(32)).decode())\""
                ) from exc
            if len(key_bytes) != 32:
                env_var = field_name.upper()
                raise ValueError(
                    f"{env_var} must decode to exactly 32 bytes "
                    f"(AES-256-GCM key size), got {len(key_bytes)} bytes."
                )
        return self

    def get_org_key(self, org_id: str) -> bytes | None:
        """Return the decoded 32-byte AES key for org_id, or None if unknown.

        Mapping: org_id "demo-org" → field ledger_org_key_demo_org
                 org_id "acme-corp" → field ledger_org_key_acme_corp
        """
        field_name = f"ledger_org_key_{org_id.replace('-', '_').lower()}"
        value: str | None = getattr(self, field_name, None)
        if value is None:
            return None
        return base64.b64decode(value, validate=True)
