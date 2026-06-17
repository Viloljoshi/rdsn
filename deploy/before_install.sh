#!/bin/bash
set -e

DEPLOY_DIR=/home/ubuntu/radiant-shield

# Back up .env so the file overwrite from CodeDeploy never clobbers secrets
if [ -f "$DEPLOY_DIR/.env" ]; then
  cp "$DEPLOY_DIR/.env" /home/ubuntu/.env.codedeploy-backup
fi

# Ensure the deploy directory is owned by ubuntu
mkdir -p "$DEPLOY_DIR"
chown -R ubuntu:ubuntu "$DEPLOY_DIR"
