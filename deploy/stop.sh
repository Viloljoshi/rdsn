#!/bin/bash
DEPLOY_DIR=/home/ubuntu/radiant-shield

if [ -f "$DEPLOY_DIR/docker-compose.yml" ]; then
  cd "$DEPLOY_DIR"
  docker compose down --remove-orphans --timeout 30 || true
fi
