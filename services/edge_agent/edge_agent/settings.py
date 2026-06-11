"""Edge agent configuration.

Subclasses the shared BaseAppSettings (env + .env). The vault master key is
validated fail-fast (32 bytes) when provided inline; otherwise it is loaded from
``edge_key_path`` by keymgr at startup. The master key is never transmitted to
central — it exists only on the edge host.
"""

import base64
import binascii
from typing import Annotated

from pydantic import field_validator, model_validator
from pydantic_settings import NoDecode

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

    # ── DICOM C-STORE SCP (inbound — PACS push ingest) ───────────────────────
    # Disabled by default. The trust boundary is the NETWORK, not the AE
    # allowlist: scp_bind_host has NO 0.0.0.0 default (operator must bind the
    # interface facing the PACS) and a source-IP firewall ACL to the PACS is
    # mandatory (see docs). The allowlist is fail-closed defense-in-depth.
    scp_enabled: bool = False
    scp_ae_title: str = "RADIANTSHIELD"
    scp_bind_host: str = ""                 # REQUIRED when scp_enabled (no 0.0.0.0 default)
    scp_port: int = 11115                   # avoid colliding with local_pacs_port (11112)
    # NoDecode: stop pydantic-settings from JSON-decoding the env value at the
    # source layer (it would choke on a plain "PACS1,PACS2"); the field_validator
    # below parses CSV *or* JSON instead.
    allowed_calling_aes: Annotated[list[str], NoDecode] = []  # fail-closed: empty ⇒ reject all
    scp_idle_threshold_seconds: int = 30    # study quiescent this long ⇒ eligible to flush
    scp_timer_interval_seconds: int = 10    # sweep cadence
    scp_max_buffer_age_seconds: int = 3600  # force-evict abandoned/never-idle studies
    scp_max_pending_studies: int = 100      # backpressure ceiling (→ 0xA700)
    scp_max_staged_mb: int = 20000          # total incoming-dir ceiling (→ 0xA700)
    scp_max_file_mb: int = 100              # per-instance ENCODED byte cap
    scp_max_decoded_file_mb: int = 300      # per-instance DECODED cap (decompression-bomb guard)
    scp_maximum_associations: int = 10      # pynetdicom ae.maximum_associations
    scp_incoming_dir: str = "edge_scp_incoming"  # PHI-bearing pre-anonymisation bytes

    @property
    def scp_max_file_bytes(self) -> int:
        return self.scp_max_file_mb * 1024 * 1024

    @property
    def scp_max_decoded_file_bytes(self) -> int:
        return self.scp_max_decoded_file_mb * 1024 * 1024

    @property
    def scp_max_staged_bytes(self) -> int:
        return self.scp_max_staged_mb * 1024 * 1024

    @field_validator("allowed_calling_aes", mode="before")
    @classmethod
    def _parse_allowed_aes(cls, v):
        """Accept a comma-separated string OR a JSON list from env.

        Operators set a plain list (``ALLOWED_CALLING_AES=PACS1,PACS2``); the
        default pydantic-settings list parser only accepts JSON.
        """
        if isinstance(v, str):
            s = v.strip()
            if not s:
                return []
            if s.startswith("["):
                import json
                return json.loads(s)
            return [item.strip() for item in s.split(",") if item.strip()]
        return v

    @model_validator(mode="after")
    def _validate_scp(self) -> "EdgeSettings":
        """Fail-closed SCP config: enabling it requires an explicit bind host
        AND a non-empty allowlist, and a valid AE title."""
        if self.scp_enabled:
            if not self.scp_bind_host.strip():
                raise ValueError(
                    "SCP_ENABLED requires SCP_BIND_HOST — bind the specific interface "
                    "facing the PACS (no 0.0.0.0 default). The network ACL is the trust "
                    "boundary; see docs/edge/README.md."
                )
            if not self.allowed_calling_aes:
                raise ValueError(
                    "SCP_ENABLED requires a non-empty ALLOWED_CALLING_AES allowlist "
                    "(fail-closed) — set the hospital PACS/modality AE titles."
                )
        title = self.scp_ae_title.strip()
        if not title or len(title) > 16 or not title.isascii():
            raise ValueError("SCP_AE_TITLE must be 1–16 ASCII characters.")
        return self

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
