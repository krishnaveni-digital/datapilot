#!/usr/bin/env bash
# Deploy the latest code from GitHub to the VPS and verify it.
#   cd /opt/datapilot && bash deploy/scripts/update.sh
# Data in /srv/datapilot/outputs, .env and secrets/ are untouched.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

echo "==> Pulling latest code"
before="$(git rev-parse --short HEAD)"
git pull --ff-only
after="$(git rev-parse --short HEAD)"
echo "    ${before} -> ${after}"

echo "==> Rebuilding and restarting (only changed services are recreated)"
docker compose up -d --build --remove-orphans

echo "==> Waiting for the app to become healthy"
for _ in $(seq 1 60); do
  status="$(docker inspect -f '{{.State.Health.Status}}' "$(docker compose ps -q app)" 2>/dev/null || true)"
  [ "$status" = "healthy" ] && break
  sleep 3
done
echo "    app: ${status:-unknown}"

echo "==> Removing unused old images"
docker image prune -f >/dev/null

echo "==> Verifying the deployment"
bash scripts/verify_deployment.sh
