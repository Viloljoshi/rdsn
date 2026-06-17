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

# Pull the mac/Windows edge binaries CI published to S3 into cli-dist/ so the
# gateway image bakes them. (The Linux binary is built inside the gateway
# Dockerfile, so it is not fetched here.) Gated on CLI_BINARIES_S3_BUCKET in
# .env — unset → skip cleanly (linux-only baking still works).
#   set in .env:  CLI_BINARIES_S3_BUCKET=your-bucket   (optional AWS_REGION)
set -a; [ -f .env ] && . ./.env; set +a
if [ -n "${CLI_BINARIES_S3_BUCKET:-}" ] && command -v aws >/dev/null 2>&1; then
  echo "Syncing mac/Windows edge binaries from s3://${CLI_BINARIES_S3_BUCKET}/cli-bin/ ..."
  mkdir -p services/gateway/cli-dist
  aws s3 sync "s3://${CLI_BINARIES_S3_BUCKET}/cli-bin/" services/gateway/cli-dist/ \
    --exact-timestamps --only-show-errors || \
    echo "WARN: S3 sync failed — gateway will bake the Linux binary only."
else
  echo "CLI_BINARIES_S3_BUCKET unset (or aws CLI missing) — baking Linux binary only."
fi

# Pull latest base images and rebuild application images, then start
docker compose pull --ignore-pull-failures || true
docker compose up --build -d

# Wait for the ledger DB to be healthy, then apply any pending schema migrations.
# The init script only runs on a fresh volume, so on an existing box new
# migrations must be applied explicitly. migrate.sh is tracked + idempotent.
echo "Waiting for db-ledger to be healthy before migrating..."
for i in $(seq 1 30); do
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
