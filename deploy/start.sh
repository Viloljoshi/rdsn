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

# Pull the mac/Windows edge binaries (which this Linux box can't build — PyInstaller
# can't cross-compile) from S3 into cli-dist/ so the gateway image bakes them in.
# CI uploads them to the bucket; the box reads them here, authenticated by the EC2
# INSTANCE ROLE — no credentials, no token, no secret in .env. The Linux binary is
# built inside the gateway Dockerfile, so it's not fetched here.
#
# Read ONLY the bucket NAME from .env (a name, not a secret) — do NOT `source` the
# whole file: the auth password hashes contain '$' which a shell `source` (set -a)
# would mangle and export over what Compose reads. Compose loads .env for the
# containers; the host shell must not.
CLI_BINARIES_S3_BUCKET="$(grep -E '^[[:space:]]*CLI_BINARIES_S3_BUCKET=' .env 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d '"'\''[:space:]')"

if [ -n "${CLI_BINARIES_S3_BUCKET:-}" ] && command -v aws >/dev/null 2>&1; then
  echo "Syncing mac/Windows edge binaries from s3://${CLI_BINARIES_S3_BUCKET}/cli-bin/ (EC2 instance role)..."
  mkdir -p services/gateway/cli-dist
  if aws s3 sync "s3://${CLI_BINARIES_S3_BUCKET}/cli-bin/" services/gateway/cli-dist/ \
       --region "${AWS_REGION:-ap-south-1}" --exact-timestamps --only-show-errors; then
    echo "  synced: $(ls services/gateway/cli-dist/rshield-* 2>/dev/null | xargs -n1 basename 2>/dev/null | tr '\n' ' ')"
  else
    echo "WARN: S3 sync failed (bucket name? instance-role s3:GetObject/ListBucket perms?) — Linux-only." >&2
  fi
else
  echo "CLI_BINARIES_S3_BUCKET unset in .env (or aws CLI missing) — baking the Linux binary only (mac/Windows download will 503)."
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
