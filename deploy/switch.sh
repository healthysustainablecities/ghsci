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

ASSET_STORE="${GHSCI_ASSET_STORE:-$APP_DIR/assets}"

# Inherited when deploy.sh or migrate-to-static.sh already holds it — see the
# same block in release.sh. One lock must span build -> switch -> prune -> asset
# GC so those phases share one retained-release snapshot.
if [ "${GHSCI_DEPLOY_LOCK_HELD:-}" != "1" ]; then
  exec 9>"$APP_DIR/.deploy.lock"
  flock -n 9 || { echo "another deploy holds the lock" >&2; exit 1; }
fi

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
  #
  # Still `|| true` — cleanup runs on every exit path including failure, and a
  # hard error here would mask the real one. But it must not be SILENT: a
  # too-narrow sudoers rule once swallowed this and left the box with no API
  # liveness protection, looking like a completely successful deploy. Verify and
  # shout, because nothing else checks.
  sudo systemctl enable --now ghsci-watchdog.timer 2>/dev/null || true
  if ! systemctl is-active --quiet ghsci-watchdog.timer; then
    echo "  !! WARNING: ghsci-watchdog.timer is NOT running." >&2
    echo "     The API has no liveness watchdog — a wedged event loop will stay" >&2
    echo "     wedged. Check that ghsci may run 'systemctl enable --now ghsci-*'" >&2
    echo "     (sudo -l -U ghsci), then: sudo systemctl enable --now ghsci-watchdog.timer" >&2
  fi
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

# Which web runtime this release expects. ABSENT MEANS "node": every release
# built before the static migration predates the field, and defaulting the other
# way would leave nginx proxying to a uvicorn that cannot serve the SPA.
FRONTEND_RUNTIME="$("$TARGET/venv/bin/python" -c \
  'import json,sys; print(json.load(open(sys.argv[1])).get("frontend_runtime","node"))' \
  "$TARGET/release-manifest.json")"
say "target frontend runtime: $FRONTEND_RUNTIME"

if [ "$FRONTEND_RUNTIME" = "static" ]; then
  say "verifying the built frontend and publishing its immutable assets"
  # BEFORE the flip. A failure here leaves the old release serving and nothing
  # half-published; publishing after the flip would mean a window in which the
  # new shell is live and the chunks it names are not yet resolvable.
  #
  # Publication is deliberately not release.sh's job: that script builds only and
  # must never touch production state.
  "$TARGET/venv/bin/python" -m ghsci.tools.frontend_assets publish \
      "$TARGET/web/build" "$ASSET_STORE" \
      --manifest "$TARGET/release-manifest.json" || die "asset publication failed"
  "$TARGET/venv/bin/python" -m ghsci.tools.frontend_assets verify-store \
      "$ASSET_STORE" --manifest "$TARGET/release-manifest.json" \
      || die "asset store cannot serve this release"

  # gzip_static is NOT compiled into every nginx (unlike plain gzip). Without it
  # the precompressed .gz files are dead weight and every asset ships raw — a
  # 885 KiB first load becomes 2954 KiB. Fail here rather than let an operator
  # discover it from a flame graph.
  if command -v nginx >/dev/null 2>&1; then
    nginx -V 2>&1 | grep -q -- '--with-http_gzip_static_module' \
      || die "nginx lacks http_gzip_static_module — rebuild it or drop gzip_static
              from deploy/nginx/ghsci-static.conf before switching"
  fi
fi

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
sudo systemctl stop ghsci-api
# `ghsci-web` only exists while an adapter-node release is still a rollback
# candidate. `|| true` because it is gone on a fully migrated box, and a
# non-existent unit must not fail a switch.
sudo systemctl stop ghsci-web 2>/dev/null || true

PREVIOUS="$(basename "$(readlink -f "$APP_DIR/current" 2>/dev/null || true)" 2>/dev/null || true)"
say "switching current -> $(basename "$TARGET")"
# ln then `mv -T` — atomic rename, so `current` is never briefly absent. A
# non-atomic rm+ln leaves a window in which a starting service resolves nothing.
ln -sfn "$TARGET" "$APP_DIR/current.tmp"
mv -T "$APP_DIR/current.tmp" "$APP_DIR/current"
[ -n "$PREVIOUS" ] && [ "$PREVIOUS" != "$(basename "$TARGET")" ] \
  && printf '%s\n' "$PREVIOUS" > "$APP_DIR/.previous-release"

# The entrypoint the CI runner executes is $APP_DIR/deploy/deploy.sh, which is a
# COPY — nothing refreshed it, so a fix to any deploy script shipped in a release
# but never reached the box, and the next deploy ran the old code. (That is how
# a missing git refspec in deploy.sh survived being fixed.) Sync it from the
# release now being activated, so the scripts on disk always match what is live.
say "syncing $APP_DIR/deploy from the activated release"
rm -rf "$APP_DIR/deploy.prev"
if [ -d "$APP_DIR/deploy" ]; then mv "$APP_DIR/deploy" "$APP_DIR/deploy.prev"; fi
cp -a "$TARGET/source/deploy" "$APP_DIR/deploy"
chmod -R u+w "$APP_DIR/deploy"
rm -rf "$APP_DIR/deploy.prev"

say "reloading units and starting"
sudo install -m 0644 "$TARGET/source/deploy/systemd/"*.service "$TARGET/source/deploy/systemd/"*.timer /etc/systemd/system/ 2>/dev/null || true
# The watchdog and monitor units run these from $APP_DIR/deploy, not the release.
chmod 0755 "$APP_DIR/deploy/systemd/"*.sh 2>/dev/null || true
sudo systemctl daemon-reload
sudo systemctl start ghsci-api
if [ "$FRONTEND_RUNTIME" != "static" ]; then
  # Rolling back to an adapter-node release. Pinned to the release rather than
  # `current`, so a crash or reboot cannot restart it through a symlink that may
  # by then point at a static release with no Node server in it.
  say "starting the legacy Node web server for $(basename "$TARGET")"
  sudo systemctl start "ghsci-web@$(basename "$TARGET").service" \
    || die "legacy web unit failed — is ghsci-web@.service installed?"
  echo
  echo "  !! nginx must be on the LEGACY or TRANSITIONAL topology for this release."
  echo "     A static-topology nginx proxies everything to uvicorn, which cannot"
  echo "     serve the SPA in an adapter-node build. See deploy/migrate-to-static.sh."
  echo
fi

say "health checks"
curl -fsS --retry 30 --retry-delay 2 --retry-connrefused "$API/api/v1/health" >/dev/null || die "health check failed"
curl -fsS --retry 10 --retry-delay 2 "$API/api/v1/ready" >/dev/null || die "readiness check failed"

EXPECTED="$("$TARGET/venv/bin/python" -c \
  'import json,sys; print(json.load(open(sys.argv[1]))["code_version"])' \
  "$TARGET/release-manifest.json")"
REPORTED="$(curl -fsS "$API/api/v1/health" | grep -oE '"code_version":"[^"]*"' | cut -d'"' -f4)"
[ "$REPORTED" = "$EXPECTED" ] \
  || die "health reports code_version '$REPORTED', expected '$EXPECTED' — is release.env loaded?"

if [ "$FRONTEND_RUNTIME" = "static" ]; then
  say "frontend checks"
  # /api/v1/health passes with GHSCI_SERVER__FRONTEND_DIR unset, pointing at an
  # empty directory, or pointing at a half-copied build. None of those is a
  # healthy deployment, and none is visible from the API's own health endpoint.
  code() { curl -s -o /tmp/ghsci-switch-body -w '%{http_code}' "$API$1"; }
  [ "$(code /)" = "200" ] || die "the SPA shell is not being served at /"
  INDEX_SHA="$("$TARGET/venv/bin/python" -c \
    'import json,sys; print(json.load(open(sys.argv[1]))["frontend"]["index_html"])' \
    "$TARGET/release-manifest.json")"
  [ "$(shasum -a 256 < /tmp/ghsci-switch-body | cut -d' ' -f1)" = "$INDEX_SHA" ] \
    || die "/ served a shell that is not the one this release built"
  # A deep link exercises the client-routing fallback, which a bare / does not.
  [ "$(code /settings/population)" = "200" ] || die "deep links do not resolve"
  # An asset the shell actually names — not one we hope exists.
  ASSET="$(grep -oE '/_app/immutable/[A-Za-z0-9./_-]+\.js' \
    "$TARGET/web/build/index.html" | head -1)"
  [ -n "$ASSET" ] || die "the shell references no immutable asset"
  [ "$(code "$ASSET")" = "200" ] || die "the shell's entry asset 404s: $ASSET"
  rm -f /tmp/ghsci-switch-body
fi

# cleanup() removes the marker and restarts the watchdog.
echo
echo "switched to $(basename "$TARGET") — code_version $REPORTED"
[ -f "$APP_DIR/.previous-release" ] && echo "rollback with: deploy/switch.sh --rollback"
