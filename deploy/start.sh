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
CLI_BIN_TAG="${CLI_BIN_TAG:-cli-latest}"

# fetch_release_binaries: download the mac/Windows assets from the cli-latest
# release using ONLY curl + the token (no `gh` dependency — curl is always on the
# box). Resolves the release by tag, then pulls each asset via its API URL with
# the octet-stream Accept header (required for private-repo asset downloads).
# Echoes loud diagnostics so a wrong-scope token / missing release is obvious in
# the deploy log instead of silently degrading to Linux-only.
fetch_release_binaries() {
  local token="$1" repo="$2" tag="$3" out="$4"
  local api="https://api.github.com/repos/${repo}"
  mkdir -p "$out"

  # Resolve the release JSON for the tag.
  local rel
  rel="$(curl -fsSL -H "Authorization: Bearer ${token}" \
         -H "Accept: application/vnd.github+json" \
         "${api}/releases/tags/${tag}" 2>/dev/null)" || {
    echo "WARN: could not read release '${tag}' from ${repo} (token scope? 'Contents: read' needed). Linux-only." >&2
    return 1
  }

  local got=0 name id url
  for name in rshield-mac-arm64 rshield-mac-intel rshield-windows.exe; do
    # Extract this asset's API id from the release JSON. Use Python (guaranteed on
    # the box — the whole stack is Python) for robust parsing rather than a fragile
    # grep/tr hack that breaks on field ordering.
    id="$(printf '%s' "$rel" | python3 -c "
import json,sys
data=json.load(sys.stdin)
print(next((a['id'] for a in data.get('assets',[]) if a.get('name')=='${name}'), ''))
" 2>/dev/null)"
    if [ -z "$id" ]; then
      echo "WARN: asset ${name} not found in ${tag} — skipping." >&2
      continue
    fi
    url="${api}/releases/assets/${id}"
    if curl -fsSL -H "Authorization: Bearer ${token}" \
            -H "Accept: application/octet-stream" \
            -o "${out}/${name}" "$url" 2>/dev/null; then
      echo "  fetched ${name}"
      got=$((got + 1))
    else
      echo "WARN: download failed for ${name}." >&2
    fi
  done
  [ "$got" -gt 0 ]
}

if [ -n "${GH_BIN_TOKEN:-}" ]; then
  echo "Fetching mac/Windows edge binaries from the '${CLI_BIN_TAG}' release..."
  fetch_release_binaries "$GH_BIN_TOKEN" "$CLI_BIN_REPO" "$CLI_BIN_TAG" services/gateway/cli-dist \
    || echo "WARN: no mac/Windows binaries fetched — gateway will bake the Linux binary only."
else
  echo "GITHUB_TOKEN unset in .env — baking the Linux binary only (mac/Windows download will 503)."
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
