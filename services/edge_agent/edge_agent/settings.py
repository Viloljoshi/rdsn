"""Edge agent configuration.

Subclasses the shared BaseAppSettings (env + .env). The vault master key is
validated fail-fast (32 bytes) when provided inline; otherwise it is loaded from
``edge_key_path`` by keymgr at startup. The master key is never transmitted to
central — it exists only on the edge host.
"""

import base64
import binascii

from pydantic import model_validator

from shared.settings import BaseAppSettings


class EdgeSettings(BaseAppSettings):
    service_name: str = "edge-agent"

    # ── Central control plane ────────────────────────────────────────────────
    central_url: str = ""          # gateway base URL, e.g. https://central.example.com
    org_id: str = "demo-org"
    edge_id: str = ""              # assigned at enrollment
    edge_token: str = ""           # edge JWT (set after enrollment)
    enroll_secret: str = ""        # per-org short-TTL secret, used once at enroll

    # ── Vault master key (AES-256) ───────────────────────────────────────────
    # Prefer a protected file (edge_key_path); inline base64 is for dev/tests.
    edge_master_key: str = ""      # base64 32-byte; empty → load from edge_key_path
    edge_key_path: str = ""        # filesystem path holding the master key (0600)

    # ── Local storage: TWO separate SQLite files ─────────────────────────────
    vault_db_path: str = "edge_vault.db"   # encrypted PHI vault
    state_db_path: str = "edge_state.db"   # durable job state (no PHI)
    staging_dir: str = "edge_staging"      # de-identified bytes awaiting forward

    # ── Local PACS delivery target (for re-identified AI results) ────────────
    local_pacs_protocol: str = "cstore"    # "cstore" | "dicomweb"
    local_pacs_ae: str = ""
    local_pacs_host: str = ""
    local_pacs_port: int = 11112
    local_pacs_url: str = ""               # STOW-RS base URL when dicomweb
    local_calling_ae: str = "RADIANTSHIELD"

    # ── Runtime ──────────────────────────────────────────────────────────────
    poll_interval_seconds: int = 30
    ingest_concurrency: int = 1
    control_socket_path: str = "edge_agent.sock"

    @model_validator(mode="after")
    def _validate_master_key(self) -> "EdgeSettings":
        """Fail-fast: if an inline master key is set, it must be 32-byte base64."""
        if self.edge_master_key:
            try:
                key_bytes = base64.b64decode(self.edge_master_key, validate=True)
            except binascii.Error as exc:
                raise ValueError(
                    "EDGE_MASTER_KEY is not valid base64. Generate with: "
                    "python -c \"import base64, os; print(base64.b64encode(os.urandom(32)).decode())\""
                ) from exc
            if len(key_bytes) != 32:
                raise ValueError(
                    f"EDGE_MASTER_KEY must decode to exactly 32 bytes, got {len(key_bytes)}."
                )
        return self
