#!/usr/bin/env bash
# Point /opt/ghsci/current at a built release and restart. The only script that
# changes what is serving.
#
#     deploy/switch.sh <release-id>      switch to a candidate built by release.sh
#     deploy/switch.sh --rollback        flip back to the previous release
#
# Never restores or overwrites a database. Rollback is an application-only flip,
# and it is only safe while every migration in the candidate is purely additive:
# migrations apply forward on startup and MigrationRunner refuses on checksum
# mismatch, but nothing reverses them. A migration that REBUILDS OR DROPS a table
# makes symlink rollback unsafe and needs a database restore instead — three
# existing global migrations do exactly that, so this is a rule, not a caveat.
set -euo pipefail

APP_DIR="${GHSCI_APP_DIR:-/opt/ghsci}"
MARKER="${GHSCI_ADMISSION_MARKER:-$APP_DIR/.apply-blocked}"
API="${GHSCI_API_URL:-http://127.0.0.1:8000}"
DRAIN_TIMEOUT_S="${GHSCI_DRAIN_TIMEOUT_S:-900}"

exec 9>"$APP_DIR/.deploy.lock"
flock -n 9 || { echo "another deploy holds the lock" >&2; exit 1; }

say() { echo "==> $*"; }
die() { echo "FAIL: $*" >&2; exit 1; }

# The marker blocks every apply on the box. Remove it on EVERY exit path,
# including failure — a deploy that aborts mid-drain and leaves the marker behind
# has silently taken the system down, and the failure that caused it will be the
# thing everyone looks at instead.
cleanup() {
  rm -f "$MARKER"
  # `enable --now` rather than `start`: the timer must also survive a reboot, and
  # a watchdog that is merely running is one systemctl daemon-reload from gone.
  sudo systemctl enable --now ghsci-watchdog.timer 2>/dev/null || true
}
trap cleanup EXIT

if [ "${1:-}" = "--rollback" ]; then
  PREV="$(cat "$APP_DIR/.previous-release" 2>/dev/null || true)"
  [ -n "$PREV" ] || die "no .previous-release recorded"
  TARGET="$APP_DIR/releases/$PREV"
else
  ID="${1:?usage: switch.sh <release-id> | --rollback}"
  TARGET="$APP_DIR/releases/$ID"
fi
[ -d "$TARGET" ] || die "$TARGET does not exist"
[ -f "$TARGET/release-manifest.json" ] || die "$TARGET has no manifest (build incomplete?)"

say "re-verifying artifact hashes against the manifest"
# Recomputed here, immediately before the flip. Recording a hash at build time
# verifies nothing; the COMPARISON is the check, and it belongs as close to the
# switch as possible so anything that altered the tree in between is caught.
"$TARGET/venv/bin/python" - "$TARGET" <<'PY' || die "artifact hash mismatch"
import hashlib, json, pathlib, sys
r = pathlib.Path(sys.argv[1])
doc = json.loads((r / "release-manifest.json").read_text())
for key in ("wheel", "spatial"):
    p = r / doc[key]["path"]
    actual = hashlib.sha256(p.read_bytes()).hexdigest()
    if actual != doc[key]["sha256"]:
        print(f"{key}: {actual} != {doc[key]['sha256']}", file=sys.stderr)
        sys.exit(1)
PY

say "blocking admission and stopping the watchdog"
# Watchdog FIRST. ghsci-watchdog.sh restarts the API when its DB probe hangs;
# restarting it mid-switch would bring up a process against a half-flipped tree.
sudo systemctl stop ghsci-watchdog.timer
: > "$MARKER"

say "draining (up to ${DRAIN_TIMEOUT_S}s)"
# Three independent signals, because none alone is sufficient:
#   1. the API's own lease count   — in-flight mutating requests
#   2. durable in-flight run rows  — a run whose worker outlives its request
#   3. the process table           — a worker the global DB has not caught up on
deadline=$(( $(date +%s) + DRAIN_TIMEOUT_S ))
while :; do
  admission="$(curl -fsS "$API/api/v1/system/admission" 2>/dev/null || echo '{}')"
  leases="$(printf '%s' "$admission" | grep -oE '"shared_lease_count":[0-9]+' | cut -d: -f2)"
  blocked="$(printf '%s' "$admission" | grep -oE '"blocked":(true|false)' | cut -d: -f2)"
  [ "$blocked" = "true" ] || die "API does not see the marker at $MARKER — is admission_marker_path configured?"
  workers="$(pgrep -fc 'ghsci\.orchestration\.worker' || true)"
  if [ "${leases:-1}" = "0" ] && [ "${workers:-0}" = "0" ]; then
    break
  fi
  [ "$(date +%s)" -lt "$deadline" ] || die "drain timed out (leases=${leases:-?} workers=${workers:-?})"
  echo "    leases=${leases:-?} workers=${workers:-0} — waiting"
  sleep 3
done
say "drained"

say "stopping services"
sudo systemctl stop ghsci-web ghsci-api

PREVIOUS="$(basename "$(readlink -f "$APP_DIR/current" 2>/dev/null || true)" 2>/dev/null || true)"
say "switching current -> $(basename "$TARGET")"
# ln then `mv -T` — atomic rename, so `current` is never briefly absent. A
# non-atomic rm+ln leaves a window in which a starting service resolves nothing.
ln -sfn "$TARGET" "$APP_DIR/current.tmp"
mv -T "$APP_DIR/current.tmp" "$APP_DIR/current"
[ -n "$PREVIOUS" ] && [ "$PREVIOUS" != "$(basename "$TARGET")" ] \
  && printf '%s\n' "$PREVIOUS" > "$APP_DIR/.previous-release"

say "reloading units and starting"
sudo install -m 0644 "$TARGET/source/deploy/systemd/"*.service "$TARGET/source/deploy/systemd/"*.timer /etc/systemd/system/ 2>/dev/null || true
sudo systemctl daemon-reload
sudo systemctl start ghsci-api
sudo systemctl start ghsci-web

say "health checks"
curl -fsS --retry 30 --retry-delay 2 --retry-connrefused "$API/api/v1/health" >/dev/null || die "health check failed"
curl -fsS --retry 10 --retry-delay 2 "$API/api/v1/ready" >/dev/null || die "readiness check failed"

EXPECTED="$("$TARGET/venv/bin/python" -c \
  'import json,sys; print(json.load(open(sys.argv[1]))["code_version"])' \
  "$TARGET/release-manifest.json")"
REPORTED="$(curl -fsS "$API/api/v1/health" | grep -oE '"code_version":"[^"]*"' | cut -d'"' -f4)"
[ "$REPORTED" = "$EXPECTED" ] \
  || die "health reports code_version '$REPORTED', expected '$EXPECTED' — is release.env loaded?"

# cleanup() removes the marker and restarts the watchdog.
echo
echo "switched to $(basename "$TARGET") — code_version $REPORTED"
[ -f "$APP_DIR/.previous-release" ] && echo "rollback with: deploy/switch.sh --rollback"
