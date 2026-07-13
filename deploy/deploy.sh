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

# Ensure the built-in example fixture (Las Palmas) is seeded + drift-reconciled
# on API startup. The flag lives in the hand-maintained .env, so guarantee it
# here every deploy rather than relying on a one-time manual edit — this is what
# makes a future example-config change self-apply (deploy restarts the API, which
# reconciles). Add-if-missing, so an operator who sets it False is still honoured.
if ! grep -q '^GHSCI_EXECUTOR__SEED_BUILTIN_EXAMPLES=' "$APP_DIR/.env" 2>/dev/null; then
  echo "==> Enabling built-in example seeding (adding GHSCI_EXECUTOR__SEED_BUILTIN_EXAMPLES=true to .env)"
  echo 'GHSCI_EXECUTOR__SEED_BUILTIN_EXAMPLES=true' >> "$APP_DIR/.env"
fi

echo "==> Restarting services (API first — migrations apply on startup)"
sudo systemctl restart ghsci-api
sudo systemctl restart ghsci-web

echo "==> Health check: $HEALTH_URL"
curl -fsS --retry 15 --retry-delay 2 --retry-connrefused "$HEALTH_URL" >/dev/null

# Liveness watchdog: install/refresh the units that restart ghsci-api if its event
# loop HANGS (Restart=on-failure only catches crashes, not hangs). Idempotent, and
# non-fatal — a watchdog hiccup must not fail an otherwise-good deploy.
echo "==> Ensuring API liveness watchdog is installed + enabled"
if sudo install -m 0644 deploy/systemd/ghsci-watchdog.service deploy/systemd/ghsci-watchdog.timer /etc/systemd/system/ \
	&& sudo systemctl daemon-reload \
	&& sudo systemctl enable --now ghsci-watchdog.timer; then
	echo "    watchdog timer active"
else
	echo "    WARN: watchdog install failed (non-fatal) — check 'journalctl -u ghsci-watchdog'"
fi

echo "==> Deploy OK ($NEW)"
