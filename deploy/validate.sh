#!/bin/bash
set -e

cd /home/ubuntu/radiant-shield

# Gateway health check — give it up to 30s to become ready
for i in $(seq 1 6); do
  if curl -sf http://localhost:8000/health/live > /dev/null 2>&1; then
    echo "Gateway is healthy"
    exit 0
  fi
  echo "Waiting for gateway... ($i/6)"
  sleep 5
done

echo "ERROR: Gateway did not become healthy after deployment"
docker compose logs --tail=30 gateway
exit 1
