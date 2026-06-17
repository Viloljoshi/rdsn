#!/bin/bash
set -e

DEPLOY_DIR=/home/ubuntu/radiant-shield
cd "$DEPLOY_DIR"

# Restore .env from backup (CodeDeploy does not copy gitignored files,
# but restore it explicitly in case the backup path is newer)
if [ ! -f .env ] && [ -f /home/ubuntu/.env.codedeploy-backup ]; then
  cp /home/ubuntu/.env.codedeploy-backup .env
fi

if [ ! -f .env ]; then
  echo "ERROR: .env file not found at $DEPLOY_DIR/.env — create it before deploying"
  exit 1
fi

# Pull the mac/Windows edge binaries CI published to the GitHub Release into
# cli-dist/ so the gateway image bakes them. (The Linux binary is built inside
# the gateway Dockerfile, so it is not fetched here.) CI's cli-release.yml
# publishes them to the rolling `cli-latest` pre-release; we fetch from that tag.
# No AWS/S3 — reuses GitHub. Gated on GITHUB_TOKEN in .env (the repo is private,
# so asset download needs a token) — unset → skip cleanly (Linux-only baking).
#
# Read ONLY the token from .env — do NOT `source` the whole file. The auth
# password hashes use doubled-dollar ($$argon2id$$…) for Compose, which a shell
# `source` would mangle ($$→PID) and, via `set -a`, export over what Compose
# reads. Compose itself loads .env for the containers; the host shell must not.
GH_BIN_TOKEN="$(grep -E '^[[:space:]]*GITHUB_TOKEN=' .env 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d '"'\''[:space:]')"
CLI_BIN_REPO="${CLI_BIN_REPO:-BigStepTechnologies/radiant-shield}"
if [ -n "${GH_BIN_TOKEN:-}" ] && command -v gh >/dev/null 2>&1; then
  echo "Fetching mac/Windows edge binaries from the cli-latest release..."
  mkdir -p services/gateway/cli-dist
  GH_TOKEN="$GH_BIN_TOKEN" gh release download cli-latest \
    --repo "$CLI_BIN_REPO" \
    --pattern 'rshield-mac-arm64' --pattern 'rshield-mac-intel' --pattern 'rshield-windows.exe' \
    --dir services/gateway/cli-dist --clobber || \
    echo "WARN: release download failed — gateway will bake the Linux binary only."
else
  echo "GITHUB_TOKEN unset (or gh CLI missing) — baking Linux binary only."
fi

# Pull latest base images and rebuild application images, then start
docker compose pull --ignore-pull-failures || true
docker compose up --build -d

# Wait for the ledger DB to be healthy, then apply any pending schema migrations.
# The init script only runs on a fresh volume, so on an existing box new
# migrations must be applied explicitly. migrate.sh is tracked + idempotent.
echo "Waiting for db-ledger to be healthy before migrating..."
health=""
for _ in $(seq 1 30); do
  health="$(docker compose ps db-ledger --format '{{.Health}}' 2>/dev/null || true)"
  if [ "$health" = "healthy" ]; then
    break
  fi
  sleep 2
done

if [ "$health" = "healthy" ]; then
  DEPLOY_DIR="$DEPLOY_DIR" bash deploy/migrate.sh
else
  echo "ERROR: db-ledger did not become healthy — skipping migrations." >&2
  echo "       Apply manually once it is up:  ./deploy/migrate.sh" >&2
  exit 1
fi

# Brief wait then show running containers
sleep 5
docker compose ps
