#!/usr/bin/env bash
# GHSCI deploy — run by the GitHub Actions self-hosted runner on push to main.
# Updates /opt/ghsci to origin/main, rebuilds, restarts, health-checks.
# Idempotent + safe to re-run. The runner serializes jobs, so no overlap.
set -euo pipefail

APP_DIR="${GHSCI_APP_DIR:-/opt/ghsci}"
# Health-check the web server on its ACTUAL port (read the host .env PORT; default 3000).
WEBPORT="$(grep -E '^PORT=' "$APP_DIR/.env" 2>/dev/null | tail -1 | cut -d= -f2 | tr -d '[:space:]')"
HEALTH_URL="${GHSCI_HEALTH_URL:-http://127.0.0.1:${WEBPORT:-3000}/api/v1/catalog/enums}"

cd "$APP_DIR"

echo "==> Fetching origin/main"
OLD="$(git rev-parse HEAD)"
git fetch --prune origin
git reset --hard origin/main
NEW="$(git rev-parse HEAD)"
echo "    $OLD -> $NEW"

# Backend: reinstall only when Python deps changed (editable install runs code live).
if ! git diff --quiet "$OLD" "$NEW" -- pyproject.toml; then
  echo "==> pyproject.toml changed — reinstalling backend"
  ./.venv/bin/pip install -e .
else
  echo "==> backend deps unchanged — skipping pip install"
fi

echo "==> Building frontend (adapter-node)"
( cd svelte && npm ci && npm run build )

echo "==> Restarting services (API first — migrations apply on startup)"
sudo systemctl restart ghsci-api
sudo systemctl restart ghsci-web

echo "==> Health check: $HEALTH_URL"
curl -fsS --retry 15 --retry-delay 2 --retry-connrefused "$HEALTH_URL" >/dev/null
echo "==> Deploy OK ($NEW)"
