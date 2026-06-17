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

# Pull latest base images and rebuild application images, then start
docker compose pull --ignore-pull-failures || true
docker compose up --build -d

# Brief wait then show running containers
sleep 5
docker compose ps
