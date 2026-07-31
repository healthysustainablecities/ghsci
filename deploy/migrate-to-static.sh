#!/usr/bin/env bash
# One-time migration from the two-process topology (nginx -> Node :3000 -> uvicorn)
# to the one-process one (nginx -> uvicorn, assets off disk).
#
#     deploy/migrate-to-static.sh <release-id>   migrate to a static release
#     deploy/migrate-to-static.sh --status       report where the box currently is
#
# WHY THIS EXISTS AS ITS OWN COMMAND
#
# The end state is not reachable in one step, and switch.sh cannot own the path:
# it flips the release *before* the operator would contract nginx, so it can never
# be the thing that decides Node is safe to stop. Someone has to own the whole
# ordering — transitional nginx, asset publication, switch, validation, final
# nginx, second validation, teardown — and that is this script.
#
# Neither naive order works on its own:
#   * remove Node first  -> live nginx points at :3000, which is now dead
#   * install the final nginx first -> it proxies everything to a uvicorn that,
#     in the OLD release, has no frontend mounted
# So both serve for one window, and every request prefers the new path.
#
# Idempotent. Each phase checks whether it has already happened, so a run
# interrupted anywhere can simply be run again.
set -euo pipefail

APP_DIR="${GHSCI_APP_DIR:-/opt/ghsci}"
PUBLIC="${GHSCI_PUBLIC_URL:-https://ghsci.hpc4ai.unito.it}"
NGINX_DIR="${GHSCI_NGINX_DIR:-/etc/nginx}"
SITE="${GHSCI_NGINX_SITE:-ghsci.hpc4ai.unito.it.conf}"
HERE="$(cd "$(dirname "$0")" && pwd)"

say()  { echo "==> $*"; }
die()  { echo "FAIL: $*" >&2; exit 1; }
step() { echo; echo "--- $* ---"; }

# This script owns the lock for its whole run, including the nginx and service
# topology changes — not just the symlink flip. A deploy landing mid-migration
# would switch releases underneath a half-installed nginx.
exec 9>"$APP_DIR/.deploy.lock"
flock -n 9 || die "another deploy or migration holds $APP_DIR/.deploy.lock"
export GHSCI_DEPLOY_LOCK_HELD=1

runtime_of() {  # runtime_of <release-dir> — ABSENT MEANS NODE
  python3 -c 'import json,sys
try:
    print(json.load(open(sys.argv[1]))["frontend_runtime"])
except (OSError, KeyError, ValueError):
    print("node")' "$1/release-manifest.json" 2>/dev/null || echo node
}

current_topology() {
  if grep -q 'TRANSITIONAL' "$NGINX_DIR/$SITE" 2>/dev/null; then echo transitional
  elif grep -q '127.0.0.1:3000' "$NGINX_DIR/$SITE" 2>/dev/null; then echo legacy
  else echo static
  fi
}

if [ "${1:-}" = "--status" ]; then
  CUR="$(readlink -f "$APP_DIR/current" 2>/dev/null || true)"
  echo "current release : $(basename "${CUR:-none}")"
  echo "release runtime : $([ -n "$CUR" ] && runtime_of "$CUR" || echo unknown)"
  echo "nginx topology  : $(current_topology)"
  echo "legacy units    : $(systemctl list-units --all --no-legend 'ghsci-web*' 2>/dev/null | wc -l) present"
  echo "asset store     : $(find "${GHSCI_ASSET_STORE:-$APP_DIR/assets}" -type f 2>/dev/null | wc -l) files"
  exit 0
fi

ID="${1:?usage: migrate-to-static.sh <release-id> | --status}"
TARGET="$APP_DIR/releases/$ID"
[ -d "$TARGET" ] || die "$TARGET does not exist — build it with release.sh first"
[ "$(runtime_of "$TARGET")" = "static" ] \
  || die "release $ID is not a static build (frontend_runtime != static)"

# ---------------------------------------------------------------------------
step "1/7  pin the legacy web server to the release it belongs to"
# BEFORE `current` moves. The old ghsci-web.service runs out of /opt/ghsci/current;
# once that symlink points at a static release there is no index.js behind it, so
# a crash or a reboot in the migration window would restart it into a failure loop.
# Pinning first means the outgoing release keeps a web server that cannot be
# invalidated by the flip.
OUTGOING="$(basename "$(readlink -f "$APP_DIR/current" 2>/dev/null || true)")"
if [ -n "$OUTGOING" ] && [ "$(runtime_of "$APP_DIR/releases/$OUTGOING")" != "static" ]; then
  # Validate strictly before this becomes a systemd instance name and a path.
  case "$OUTGOING" in
    *[!A-Za-z0-9._-]*|"") die "refusing to interpolate unsafe release id: '$OUTGOING'" ;;
  esac
  sudo install -m 0644 "$HERE/systemd/ghsci-web@.service" /etc/systemd/system/
  sudo systemctl daemon-reload
  if ! systemctl is-active --quiet "ghsci-web@$OUTGOING.service"; then
    say "moving the legacy server onto ghsci-web@$OUTGOING"
    sudo systemctl stop ghsci-web 2>/dev/null || true
    sudo systemctl start "ghsci-web@$OUTGOING.service" || die "pinned legacy unit failed to start"
    for _ in $(seq 1 20); do
      curl -fsS -o /dev/null --max-time 3 http://127.0.0.1:3000/ && break
      sleep 1
    done
    curl -fsS -o /dev/null --max-time 3 http://127.0.0.1:3000/ \
      || die "pinned legacy unit is not answering on :3000"
    # Disable the unpinned unit only once its replacement is proven up.
    sudo systemctl disable ghsci-web 2>/dev/null || true
  fi
else
  say "no adapter-node release is live — nothing to pin"
fi

# ---------------------------------------------------------------------------
step "2/7  install the transitional nginx topology"
if [ "$(current_topology)" != "transitional" ]; then
  sudo install -m 0644 "$HERE/nginx/ghsci-proxy.conf"  "$NGINX_DIR/"
  sudo install -m 0644 "$HERE/nginx/ghsci-static.conf" "$NGINX_DIR/"
  sudo install -m 0644 "$HERE/nginx/ghsci.hpc4ai.unito.it.transitional.conf" "$NGINX_DIR/$SITE"
  sudo nginx -t || die "transitional nginx config is invalid"
  sudo systemctl reload nginx
  say "transitional topology live (uvicorn first, legacy :3000 as fallback)"
else
  say "already transitional"
fi

# ---------------------------------------------------------------------------
step "3/7  switch to the static release (publishes assets, then flips)"
# switch.sh publishes and verifies the asset store BEFORE the flip, so the chunks
# the incoming shell names are resolvable the instant it goes live.
"$TARGET/source/deploy/switch.sh" "$ID"

# ---------------------------------------------------------------------------
step "4/7  validate through the PUBLIC host, still transitional"
validate() {
  local phase=$1 body head asset
  body="$(mktemp)"; head="$(mktemp)"
  trap 'rm -f "$body" "$head"' RETURN

  code() { curl -sS --max-time 15 -o "$body" -D "$head" -w '%{http_code}' "$PUBLIC$1"; }

  [ "$(code /)" = "200" ] || die "[$phase] GET / failed"
  grep -qi '^content-type: *text/html' "$head" || die "[$phase] / is not HTML"
  grep -qi '^cache-control:.*no-cache' "$head" \
    || die "[$phase] the shell is missing Cache-Control: no-cache"
  [ "$(code /settings/population)" = "200" ] || die "[$phase] deep links do not resolve"
  [ "$(code /api/v1/health)" = "200" ]       || die "[$phase] the API is unreachable"
  # */* is what curl and requests send, and what makes FastAPI's frontend
  # fallback treat an unmatched path as a navigation.
  [ "$(curl -sS -o /dev/null -w '%{http_code}' -H 'Accept: */*' \
      "$PUBLIC/api/v1/nonexistent")" = "404" ] \
    || die "[$phase] an unknown /api path is not a 404 — HTML is leaking onto the API"

  # An asset the shell actually names.
  code / >/dev/null
  asset="$(grep -oE '/_app/immutable/[A-Za-z0-9./_-]+\.js' "$body" | head -1)"
  [ -n "$asset" ] || die "[$phase] the shell names no immutable asset"
  curl -sS --max-time 15 -H 'Accept-Encoding: gzip' -o /dev/null -D "$head" \
    -w '%{http_code}' "$PUBLIC$asset" | grep -q '^200$' \
    || die "[$phase] entry asset 404s: $asset"
  grep -qi '^cache-control:.*immutable' "$head" \
    || die "[$phase] $asset has no immutable cache header"
  grep -qi '^content-encoding: *gzip' "$head" \
    || echo "    WARN [$phase] $asset served uncompressed — gzip_static / .gz publication"
  grep -qi '^x-content-type-options: *nosniff' "$head" \
    || die "[$phase] $asset is missing nosniff"
  # A file that does not exist must 404, never fall back to the shell.
  [ "$(code /_app/immutable/definitely-not-here.js)" = "404" ] \
    || die "[$phase] a missing asset returns the SPA shell instead of 404"
  say "[$phase] shell, deep link, API, guard, asset, headers — all good"
}
validate transitional

# ---------------------------------------------------------------------------
step "5/7  contract nginx to the final topology"
sudo install -m 0644 "$HERE/nginx/ghsci.hpc4ai.unito.it.conf" "$NGINX_DIR/$SITE"
sudo nginx -t || die "final nginx config is invalid — the transitional one is still loaded"
sudo systemctl reload nginx

# ---------------------------------------------------------------------------
step "6/7  validate again, now with no legacy fallback"
# The same checks, deliberately repeated. Until now every one of them could have
# been satisfied by the legacy server behind @legacy; only this pass proves the
# static path stands on its own.
validate final

# ---------------------------------------------------------------------------
step "7/7  stop the legacy web server"
# Last, and only now. The unit FILE stays installed but disabled: rollback to an
# adapter-node release needs it, and those releases remain rollback candidates
# until they are pruned. Delete /etc/systemd/system/ghsci-web@.service once
# `deploy/migrate-to-static.sh --status` reports no adapter-node release left.
if [ -n "$OUTGOING" ]; then
  sudo systemctl stop "ghsci-web@$OUTGOING.service" 2>/dev/null || true
  sudo systemctl disable "ghsci-web@$OUTGOING.service" 2>/dev/null || true
fi
sudo systemctl stop ghsci-web 2>/dev/null || true
sudo systemctl disable ghsci-web 2>/dev/null || true

say "enabling the frontend synthetic monitor"
sudo install -m 0644 "$HERE/systemd/ghsci-frontend-monitor.service" /etc/systemd/system/
sudo install -m 0644 "$HERE/systemd/ghsci-frontend-monitor.timer"   /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ghsci-frontend-monitor.timer

echo
echo "migrated to $ID — nginx -> uvicorn, assets from ${GHSCI_ASSET_STORE:-$APP_DIR/assets}"
echo
echo "  rollback to an adapter-node release:"
echo "    deploy/switch.sh --rollback      (starts ghsci-web@<id>, warns about nginx)"
echo "    then reinstall the transitional or legacy nginx config"
echo
echo "  once no adapter-node release remains under releases/:"
echo "    sudo rm /etc/systemd/system/ghsci-web@.service && sudo systemctl daemon-reload"
