#!/usr/bin/env bash
# GHSCI frontend synthetic monitor — probes the PUBLIC URL and only reports.
#
# Deliberately NOT part of ghsci-watchdog.sh, and deliberately without restart
# authority. Every way the frontend breaks is a way restarting uvicorn cannot fix:
#
#   nginx config      — reloaded wrong, or the static location dropped
#   permissions       — nginx cannot read /opt/ghsci/assets
#   missing assets    — publication skipped, or GC swept something still in use
#   TLS               — expired or misissued certificate
#   version mismatch  — a switch half-applied, shell and API from different releases
#
# Restarting the API repairs none of them, and a restart loop against a config
# problem turns a broken page into a broken API as well. So this alerts and stops.
# The API watchdog keeps restart authority for the one failure it can actually
# repair: a wedged event loop.
#
# Checks the public host, not loopback: everything interesting — nginx, TLS,
# gzip_static, the asset store — sits between the two, and loopback sees none of it.
#
# HTTP 200 alone proves nothing. An error page, a JSON body, or a stale shell from
# a previous release all return 200, so each of those is checked explicitly.
#
# Alerting, not just logging: every result also goes to the `frontend`
# heartbeat (GHSCI_FRONTEND_HEARTBEAT_URL in /etc/ghsci/ops.env), so a failure
# reaches a person and a monitor that stops running is noticed too. Off while
# the URL is unset (ghsci-heartbeat.sh).
set -uo pipefail

BASE="${GHSCI_MONITOR_BASE:-https://ghsci.hpc4ai.unito.it}"
APP_DIR="${GHSCI_APP_DIR:-/opt/ghsci}"
TIMEOUT="${GHSCI_MONITOR_TIMEOUT:-10}"
TAG="ghsci-frontend"
HEARTBEAT="${GHSCI_HEARTBEAT:-$(dirname "$0")/ghsci-heartbeat.sh}"

heartbeat() { if [ -x "$HEARTBEAT" ]; then "$HEARTBEAT" "$@"; fi; }
fail() {
  logger -t "$TAG" -p daemon.err "FAIL: $*"
  echo "FAIL: $*" >&2
  heartbeat fail frontend "FAIL: $* ($BASE)"
  exit 1
}
note() { logger -t "$TAG" -p daemon.info "$*"; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# --- 1) The shell is HTML, not an error page that happens to return 200 ---
status="$(curl -sS --max-time "$TIMEOUT" -o "$tmp/shell" -D "$tmp/head" \
  -w '%{http_code}' "$BASE/" 2>"$tmp/err")" \
  || fail "GET / did not complete: $(tr -d '\n' < "$tmp/err")"
[ "$status" = "200" ] || fail "GET / returned $status"
grep -qi '^content-type: *text/html' "$tmp/head" \
  || fail "GET / is not text/html — an error page or JSON is being served"

# --- 2) It is a SvelteKit shell, not merely some HTML ---
# The app mounts into this element; its absence means the served document is not
# the built shell even if it parses as HTML.
grep -q 'data-sveltekit\|/_app/immutable/' "$tmp/shell" \
  || fail "GET / has no SvelteKit markers — is this the built shell?"

# --- 3) The shell matches the release that is actually deployed ---
# Catches a half-applied switch: nginx serving a cached or stale document while
# the API has already moved on.
manifest="$APP_DIR/current/release-manifest.json"
if [ -r "$manifest" ]; then
  want="$(python3 -c \
    'import json,sys; print(json.load(open(sys.argv[1]))["frontend"]["index_html"])' \
    "$manifest" 2>/dev/null || true)"
  if [ -n "$want" ]; then
    got="$(shasum -a 256 < "$tmp/shell" | cut -d' ' -f1)"
    [ "$got" = "$want" ] || fail "the served shell is not the deployed release's shell"
  fi
fi

# --- 4) An asset the shell actually names resolves, compressed and cacheable ---
asset="$(grep -oE '/_app/immutable/[A-Za-z0-9./_-]+\.js' "$tmp/shell" | head -1)"
[ -n "$asset" ] || fail "the shell references no immutable asset"
astatus="$(curl -sS --max-time "$TIMEOUT" -H 'Accept-Encoding: gzip' \
  -o /dev/null -D "$tmp/ahead" -w '%{http_code}' "$BASE$asset")" \
  || fail "asset request did not complete: $asset"
[ "$astatus" = "200" ] || fail "the shell's entry asset returned $astatus: $asset"
grep -qi '^content-type: *text/javascript\|^content-type: *application/javascript' \
  "$tmp/ahead" || fail "$asset is not served as JavaScript — check the nginx MIME map
                        (with nosniff, a wrong type is a hard failure in the browser)"
grep -qi '^content-encoding: *gzip' "$tmp/ahead" \
  || note "WARN: $asset served uncompressed — is gzip_static on and the .gz published?"
grep -qi '^cache-control:.*immutable' "$tmp/ahead" \
  || note "WARN: $asset has no immutable cache header — every reload refetches it"

# --- 5) The API agrees about which release is live ---
if [ -r "$manifest" ]; then
  want_version="$(python3 -c \
    'import json,sys; print(json.load(open(sys.argv[1]))["code_version"])' \
    "$manifest" 2>/dev/null || true)"
  reported="$(curl -sS --max-time "$TIMEOUT" "$BASE/api/v1/health" \
    | grep -oE '"code_version":"[^"]*"' | cut -d'"' -f4 || true)"
  [ -z "$want_version" ] || [ "$reported" = "$want_version" ] \
    || fail "API reports code_version '$reported', deployed release is '$want_version'"
fi

note "ok: shell, entry asset and API version all agree"
heartbeat ok frontend "ok: shell, entry asset and API version all agree ($BASE)"
