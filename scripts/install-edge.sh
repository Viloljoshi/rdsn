#!/usr/bin/env bash
#
# RadiantShield Edge Node installer.
#
#   curl -fsSL https://<host>/install-edge.sh | bash
#
# Installs the edge agent + CLI on the client's own server and registers a
# long-running systemd service. Native install is the primary form factor:
# it gives the daemon direct host filesystem access to bulk ingest folders and
# keeps the vault master key on a known host path under host permissions.
#
# SAFETY: this installer is idempotent and NEVER overwrites an existing vault
# master key — overwriting it would orphan every vaulted PHI record. Re-running
# upgrades the code and config template only.
#
set -euo pipefail

INSTALL_DIR="${RADIANTSHIELD_DIR:-/opt/radiantshield-edge}"
DATA_DIR="${RADIANTSHIELD_DATA:-/var/lib/radiantshield-edge}"
ENV_FILE="${DATA_DIR}/edge.env"
SERVICE_NAME="radiantshield-edge"
SOURCE="${RADIANTSHIELD_SOURCE:-radiantshield-edge}"   # PyPI/registry name or a path/URL

log()  { printf '\033[1;36m[edge-install]\033[0m %s\n' "$*"; }
err()  { printf '\033[1;31m[edge-install] ERROR:\033[0m %s\n' "$*" >&2; }
die()  { err "$*"; exit 1; }

# ── 1. Prerequisites ─────────────────────────────────────────────────────────
command -v uv >/dev/null 2>&1 || die "uv is required (https://docs.astral.sh/uv/). Install it, then re-run."
if ! uv python find 3.12 >/dev/null 2>&1; then
  log "Python 3.12 not found via uv — uv will fetch it on install."
fi

# ── 2. Directories (root-owned data dir, restrictive perms) ──────────────────
log "Creating ${INSTALL_DIR} and ${DATA_DIR}"
mkdir -p "${INSTALL_DIR}" "${DATA_DIR}/staging"
chmod 700 "${DATA_DIR}"

# ── 3. Install the package (idempotent; upgrades on re-run) ──────────────────
log "Installing the edge agent from '${SOURCE}'"
uv tool install --force "${SOURCE}" || die "uv tool install failed for '${SOURCE}'."

# ── 4. Config template — created once, NEVER clobbered ───────────────────────
if [[ -f "${ENV_FILE}" ]]; then
  log "Config ${ENV_FILE} already exists — leaving it untouched."
else
  log "Writing config template ${ENV_FILE} (edit it, then enroll)"
  cat > "${ENV_FILE}" <<EOF
# RadiantShield edge configuration. Fill in before enrolling.
CENTRAL_URL=https://central.example.com
ORG_ID=demo-org
ENROLL_SECRET=

# Storage (host paths; the vault + master key must be backed up — SEPARATELY from
# each other — or PHI re-identification becomes impossible after a host failure).
VAULT_DB_PATH=${DATA_DIR}/edge_vault.db
STATE_DB_PATH=${DATA_DIR}/edge_state.db
STAGING_DIR=${DATA_DIR}/staging
EDGE_KEY_PATH=${DATA_DIR}/edge_master.key
CONTROL_SOCKET_PATH=${DATA_DIR}/edge_agent.sock

# Local PACS delivery target for re-identified AI results.
LOCAL_PACS_PROTOCOL=cstore
LOCAL_PACS_AE=
LOCAL_PACS_HOST=
LOCAL_PACS_PORT=11112
# For STOW-RS instead: LOCAL_PACS_PROTOCOL=dicomweb and set LOCAL_PACS_URL.
LOCAL_PACS_URL=
EOF
  chmod 600 "${ENV_FILE}"
fi

# Guard: the installer must never regenerate/overwrite a live key.
if [[ -f "${DATA_DIR}/edge_master.key" ]]; then
  log "Existing vault master key detected — preserved (not regenerated)."
fi

# ── 5. systemd service (if available) ────────────────────────────────────────
if command -v systemctl >/dev/null 2>&1 && [[ -d /etc/systemd/system ]]; then
  log "Installing systemd unit ${SERVICE_NAME}.service"
  cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=RadiantShield Edge Node
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
EnvironmentFile=${ENV_FILE}
ExecStart=$(command -v radiantshield-agent)
Restart=on-failure
RestartSec=5
# Harden: no new privileges, private tmp, read-only system except the data dir.
NoNewPrivileges=true
PrivateTmp=true
ReadWritePaths=${DATA_DIR}

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  log "Edit ${ENV_FILE}, then: radiantshield enroll && systemctl enable --now ${SERVICE_NAME}"
else
  log "systemd not detected. Run the daemon manually:"
  log "  set -a && source ${ENV_FILE} && set +a && radiantshield-agent &"
fi

log "Install complete. Next: edit ${ENV_FILE}, run 'radiantshield enroll', start the service, then 'radiantshield ingest /path/to/dicom'."
