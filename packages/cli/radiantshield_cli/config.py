"""Edge CLI configuration.

Resolution order (highest priority first):
  1. Environment variables (``RS_*``)
  2. ``~/.radiantshield/config.toml`` (written by ``rs init``)
  3. Built-in defaults (``constants``)

The config file holds non-secret connection details. The login password is
optional in the file — prefer the ``RS_PASSWORD`` env var or an interactive
prompt on locked-down edge boxes. The JWT is cached separately in
``~/.radiantshield/token`` with ``0600`` permissions, never in the config file.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import tomli_w

from . import constants


def config_home() -> Path:
    """Base directory for all CLI state. Overridable via ``RS_HOME`` (useful
    for tests and for running multiple edge profiles on one box)."""
    return Path(os.environ.get("RS_HOME", str(Path.home() / ".radiantshield")))


@dataclass(slots=True)
class Config:
    """Resolved edge configuration."""

    # Platform control plane
    gateway_url: str = constants.DEFAULT_GATEWAY_URL
    username: str = "admin"
    password: str | None = None  # prefer RS_PASSWORD / prompt over storing here

    # Organisation/site this edge belongs to. Set by the package builder; scopes
    # the local PHI ledger rows. Never sent raw PHI off-box.
    org_id: str = "demo-org"

    # Human-friendly name for THIS edge CLI instance. Set by the package builder
    # ("name the CLI before download") and reported with every study status event
    # so the dashboard can show which edge/CLI a study came from. Non-PHI.
    cli_name: str | None = None

    # Platform DICOM ingestion (where imported studies are C-STOREd to)
    scp_host: str = constants.DEFAULT_SCP_HOST
    scp_port: int = constants.DEFAULT_SCP_PORT
    scp_ae: str = constants.DEFAULT_SCP_AE

    # Hospital PACS (export target + doctor C-ECHO target). Optional until
    # export/agent are used.
    pacs_host: str | None = None
    pacs_port: int | None = None
    pacs_ae: str | None = None

    # This CLI's identity as a DICOM node (calling AE for sends, listening AE
    # for the agent).
    edge_ae: str = constants.DEFAULT_EDGE_AE
    edge_listen_port: int = constants.DEFAULT_EDGE_LISTEN_PORT

    # Where this edge gets its studies from. "pacs" = listen for C-STORE from a
    # PACS (the agent's SCP); "local" = continuously watch a local folder and
    # anonymise any DICOM/ZIP dropped into it. Set by the package builder.
    input_source: str = "pacs"        # "pacs" | "local"
    watch_folder: str | None = None   # folder to watch when input_source == "local"
    # Optional local destination: when set, a copy of each anonymised study is
    # written here (under <output_folder>/<alias_id>/) in addition to being
    # uploaded to the platform. Useful for local-mode sites that want the
    # PHI-free files on disk.
    output_folder: str | None = None

    # AI vendor destination (Phase 2 — forward anonymised studies for analysis).
    # ai_transport: "none" (don't forward) | "cstore" | "stow".
    ai_transport: str = "none"
    ai_dest_ae: str | None = None
    ai_dest_host: str | None = None
    ai_dest_port: int | None = None
    ai_dest_url: str | None = None  # DICOMweb STOW-RS base URL
    # Hold studies for human approval before forwarding to AI (Phase 2 gate).
    review_required: bool = False
    # Require an operator passphrase to unlock the PHI ledger (envelope-wrapped
    # key). When true, the ledger key is generated at the edge and wrapped with a
    # scrypt-derived KEK — the agent + `ledger` viewer need the passphrase.
    ledger_passphrase_required: bool = False

    # Mode flags baked by the package builder.
    mode_anon: bool = True   # anonymisation engine enabled
    mode_gate: bool = False  # assurance gate enabled

    # Assurance Gate — separate C-STORE SCP that verifies already-anonymised DICOMs.
    gate_ae: str = "RS_GATE"
    gate_port: int = 11120

    # Non-persisted derived paths
    home: Path = field(default_factory=config_home)

    # ── Paths ───────────────────────────────────────────────────────────────
    @property
    def config_path(self) -> Path:
        return self.home / "config.toml"

    @property
    def token_path(self) -> Path:
        return self.home / "token"

    @property
    def jobs_dir(self) -> Path:
        return self.home / "jobs"

    @property
    def ledger_path(self) -> Path:
        """Local encrypted PHI vault (SQLite). PHI never leaves the edge box."""
        return self.home / "ledger.db"

    @property
    def ledger_key_path(self) -> Path:
        """Fallback key file (mode 0600) when no OS keystore is available."""
        return self.home / "ledger.key"

    @property
    def ledger_keywrap_path(self) -> Path:
        """Passphrase-wrapped ledger key (envelope). Used when a passphrase is required."""
        return self.home / "ledger.keywrap"

    @property
    def pin_cache_path(self) -> Path:
        """Short-lived PIN-cache (0600): machine-bound, expiring copy of the
        unwrapped ledger key so a successful PIN entry can be reused for a few
        minutes across separate ``rshield`` invocations (opt-in, sudo-style)."""
        return self.home / ".pin-cache"

    @property
    def profiles_path(self) -> Path:
        """Anonymisation profiles baked into the package by the platform's form."""
        return self.home / "profiles.toml"

    # ── Serialisation ─────────────────────────────────────────────────────────
    def _persistable(self) -> dict:
        """Fields written to config.toml (excludes derived paths and None)."""
        data = asdict(self)
        data.pop("home", None)
        return {k: v for k, v in data.items() if v is not None}

    def save(self) -> Path:
        """Write the config to ``config.toml`` (creating the home dir)."""
        self.home.mkdir(parents=True, exist_ok=True)
        with self.config_path.open("wb") as fh:
            tomli_w.dump(self._persistable(), fh)
        # config may contain a password — restrict permissions defensively.
        try:
            self.config_path.chmod(0o600)
        except OSError:
            pass
        return self.config_path


# ── Env coercion helpers ─────────────────────────────────────────────────────

def _env_str(name: str) -> str | None:
    val = os.environ.get(name)
    return val if val not in (None, "") else None


def _env_int(name: str) -> int | None:
    val = _env_str(name)
    if val is None:
        return None
    try:
        return int(val)
    except ValueError:
        return None


_ENV_MAP_STR = {
    "gateway_url": "RS_GATEWAY_URL",
    "username": "RS_USERNAME",
    "password": "RS_PASSWORD",
    "org_id": "RS_ORG_ID",
    "cli_name": "RS_CLI_NAME",
    "input_source": "RS_INPUT_SOURCE",
    "watch_folder": "RS_WATCH_FOLDER",
    "output_folder": "RS_OUTPUT_FOLDER",
    "ai_transport": "RS_AI_TRANSPORT",
    "ai_dest_ae": "RS_AI_DEST_AE",
    "ai_dest_host": "RS_AI_DEST_HOST",
    "ai_dest_url": "RS_AI_DEST_URL",
    "scp_host": "RS_SCP_HOST",
    "scp_ae": "RS_SCP_AE",
    "pacs_host": "RS_PACS_HOST",
    "pacs_ae": "RS_PACS_AE",
    "edge_ae": "RS_EDGE_AE",
}
_ENV_MAP_INT = {
    "scp_port": "RS_SCP_PORT",
    "pacs_port": "RS_PACS_PORT",
    "edge_listen_port": "RS_EDGE_LISTEN_PORT",
    "ai_dest_port": "RS_AI_DEST_PORT",
}


def load_config() -> Config:
    """Load config from file, then overlay environment variables."""
    home = config_home()
    data: dict = {}
    cfg_file = home / "config.toml"
    if cfg_file.is_file():
        with cfg_file.open("rb") as fh:
            data = tomllib.load(fh)

    cfg = Config(home=home)
    # Apply file values onto known fields only (ignore unknown keys gracefully).
    known = {f for f in Config.__dataclass_fields__ if f != "home"}
    for key, value in data.items():
        if key in known:
            setattr(cfg, key, value)

    # Overlay env
    for field_name, env_name in _ENV_MAP_STR.items():
        val = _env_str(env_name)
        if val is not None:
            setattr(cfg, field_name, val)
    for field_name, env_name in _ENV_MAP_INT.items():
        val = _env_int(env_name)
        if val is not None:
            setattr(cfg, field_name, val)

    return cfg
