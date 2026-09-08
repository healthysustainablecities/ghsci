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
#: One-time escape for the deploy that makes the admission probe public, and
#: nothing else. That deploy drains the OLD API, which still answers 401, so the
#: refusal check below would abort the only release able to fix it — the same
#: "cannot bootstrap itself" shape as the immutable-release migration in
#: docs/DEPLOY.md. Set it for that single run; a deploy that needs it twice is
#: telling you the route did not actually become public.
ALLOW_REFUSED_PROBE="${GHSCI_DRAIN_ALLOW_REFUSED:-0}"

ASSET_STORE="${GHSCI_ASSET_STORE:-$APP_DIR/assets}"

# Inherited when deploy.sh already holds it — see the same block in release.sh.
# One lock must span build -> switch -> prune -> asset GC so those phases share
# one retained-release snapshot.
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
# Signals have to EXIT rather than fall through. Bash resumes the script exactly
# where it left off once a handler returns, so trapping INT/TERM with `cleanup`
# itself — the shape release.sh uses, which it can afford because ITS handler
# ends in `exit "$rc"` — would run the cleanup and then carry on switching, and a
# cancelled deploy would flip the symlink anyway. Exiting here routes through the
# EXIT trap above, so cleanup still runs exactly once.
#
# Trapping them explicitly at all, rather than leaning on the EXIT trap: whether
# a bare EXIT trap fires for a signalled shell is bash-version dependent, and
# this runs on whatever bash the runner has. Being explicit does not rely on it.
#
# This narrows the window; it does not close it. SIGKILL cannot be trapped, so a
# hard-killed run still strands the marker — which is why deploy.sh removes it
# unconditionally on the next run, and why that belt-and-braces stays.
trap 'exit 130' INT
trap 'exit 143' TERM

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
# built before the static migration predates the field.
#
# Only "static" is supported. The adapter-node topology was retired along with
# the Node server, its systemd unit and the transitional nginx config, so there
# is nothing here that could bring such a release up — and a switch that
# half-worked (API running, no SPA, nginx pointing at a dead port) is worse than
# one that refuses. Recovering that far back means rebuilding from a commit that
# predates the migration, which ships its own web unit and nginx config.
FRONTEND_RUNTIME="$("$TARGET/venv/bin/python" -c \
  'import json,sys; print(json.load(open(sys.argv[1])).get("frontend_runtime","node"))' \
  "$TARGET/release-manifest.json")"
[ "$FRONTEND_RUNTIME" = "static" ] || die \
  "release $(basename "$TARGET") declares frontend_runtime='$FRONTEND_RUNTIME', but
   only 'static' is supported since the Node runtime was retired. To run a
   pre-migration release you need the adapter-node web unit and nginx topology
   from that commit — rebuild it from there rather than switching to it here."

# Once multi-user enforcement has been activated, this box must never serve a
# build that predates it. The check reads the ACTIVATION SENTINEL, not
# auth.sqlite: the sentinel lives outside data_dir and outside every backup, so
# it survives a factory reset and a database restore — which is exactly the
# situation ("we restored last month's data") where a rollback to a pre-auth
# release is most tempting and most catastrophic. Such a release would happily
# serve every project in the deployment to anyone who can reach the host, with
# nothing in its own code to object.
#
# Recovering from this deliberately requires the documented offline break-glass
# procedure (docs/DEPLOY.md), not a flag on this script.
AUTH_SENTINEL="${GHSCI_AUTH_SENTINEL:-$APP_DIR/.auth-enforced}"
if [ -f "$AUTH_SENTINEL" ]; then
  SUPPORTS_AUTH="$("$TARGET/venv/bin/python" -c \
    'import json,sys; print("yes" if json.load(open(sys.argv[1])).get("supports_auth_enforcement") else "no")' \
    "$TARGET/release-manifest.json")"
  [ "$SUPPORTS_AUTH" = "yes" ] || die \
    "this deployment has activated multi-user enforcement ($AUTH_SENTINEL exists),
   but release $(basename "$TARGET") does not declare supports_auth_enforcement.
   Switching to it would serve every project unauthenticated. Pick an
   auth-capable release, or follow the offline break-glass procedure in
   docs/DEPLOY.md (which starts by denying all traffic at nginx)."
fi

say "verifying the built frontend and publishing its immutable assets"
# BEFORE the flip. A failure here leaves the old release serving and nothing
# half-published; publishing after the flip would mean a window in which the new
# shell is live and the chunks it names are not yet resolvable.
#
# Publication is deliberately not release.sh's job: that script builds only and
# must never touch production state.
"$TARGET/venv/bin/python" -m ghsci.tools.frontend_assets publish \
    "$TARGET/web/build" "$ASSET_STORE" \
    --manifest "$TARGET/release-manifest.json" || die "asset publication failed"
"$TARGET/venv/bin/python" -m ghsci.tools.frontend_assets verify-store \
    "$ASSET_STORE" --manifest "$TARGET/release-manifest.json" \
    || die "asset store cannot serve this release"

# gzip_static is NOT compiled into every nginx (unlike plain gzip). Without it the
# precompressed .gz files are dead weight and every asset ships raw — an 885 KiB
# first load becomes 2954 KiB. Fail here rather than let an operator discover it
# from a flame graph.
if command -v nginx >/dev/null 2>&1; then
  nginx -V 2>&1 | grep -q -- '--with-http_gzip_static_module' \
    || die "nginx lacks http_gzip_static_module — rebuild it or drop gzip_static
            from deploy/nginx/ghsci-app.conf before switching"
fi

say "blocking admission and stopping the watchdog"
# Watchdog FIRST. ghsci-watchdog.sh restarts the API when its DB probe hangs;
# restarting it mid-switch would bring up a process against a half-flipped tree.
sudo systemctl stop ghsci-watchdog.timer
: > "$MARKER"

say "draining (up to ${DRAIN_TIMEOUT_S}s)"
# What is actually holding the drain. The loop used to print a bare count, which
# is the one thing that cannot be acted on: "workers=1" for fifteen minutes is
# indistinguishable between a legitimate multi-hour run and a stray process no
# parent will ever reap, and telling them apart needed shell access on the box.
# PPID and ELAPSED settle it in the deploy log itself.
describe_workers() {
  for pid in $worker_pids; do
    ps -o pid=,ppid=,etime=,args= -p "$pid" 2>/dev/null | awk '
      { orphan = ($2 == 1) ? "  <-- ORPHAN (parent is init; will never be reaped)" : ""
        printf "     pid=%s ppid=%s elapsed=%s%s\n", $1, $2, $3, orphan }'
  done
}

# Two independent signals, because neither alone is sufficient:
#   1. the API's own lease count   — in-flight mutating requests
#   2. the process table           — a worker outlives the request that started
#      it, so a run in flight shows up here long after its lease is released
#
# (An earlier version of this comment claimed a third signal, durable in-flight
# run rows. No such check exists here — and a comment describing a gate that is
# not in the code is worse than no comment, because the missing coverage reads
# as covered.)
deadline=$(( $(date +%s) + DRAIN_TIMEOUT_S ))
# An API that does not ANSWER is not the same as one that answers without
# seeing the marker, and conflating them is how a failed start locks the box
# out of every subsequent deploy — `switch.sh --rollback` included, since it
# runs this same gate. A dead API has no in-flight requests by definition, so
# it drains trivially; the misconfiguration below still aborts.
#
# Not on the first miss, though: a momentary blip while requests ARE in flight
# would otherwise skip the lease check. Unreachable has to persist.
unreachable_polls=0
UNREACHABLE_POLLS_BEFORE_PROCEEDING=3
while :; do
  if admission="$(curl -fsS "$API/api/v1/system/admission" 2>/dev/null)"; then
    unreachable_polls=0
    blocked="$(printf '%s' "$admission" | grep -oE '"blocked":(true|false)' | cut -d: -f2)"
    # Reachable but blind to the marker is a REAL misconfiguration — the API
    # would keep admitting work while we tear the tree out from under it.
    [ "$blocked" = "true" ] || die "API does not see the marker at $MARKER — is admission_marker_path configured?"
    leases="$(printf '%s' "$admission" | grep -oE '"shared_lease_count":[0-9]+' | cut -d: -f2)"
  else
    # `curl -f` fails identically for "nothing is listening" and "the server
    # answered, and the answer was no". Those are opposite situations: the first
    # drains trivially, the second means the gate is BLIND — it can read neither
    # the lease count nor `blocked`, and proceeding tears the tree out from under
    # whatever is in flight. That is not hypothetical: /api/v1/system/admission
    # sat behind the admin gate, so on an auth-enforced host every deploy logged
    # "API is not answering" about a healthy API and switched with the barrier
    # half-off. The route is public now; this keeps a future re-gating loud
    # instead of silent.
    probe_status="$(curl -s -o /dev/null -w '%{http_code}' \
      "$API/api/v1/system/admission" 2>/dev/null || echo 000)"
    case "$probe_status" in
      401|403)
        if [ "$ALLOW_REFUSED_PROBE" = "1" ]; then
          say "admission probe REFUSED (HTTP $probe_status) — proceeding because
   GHSCI_DRAIN_ALLOW_REFUSED=1. The lease count and the marker assertion are
   NOT in force for this switch."
        else
          die "the admission probe was REFUSED (HTTP $probe_status), not unanswered.
   The drain cannot see in-flight leases or the admission marker, so it must not
   proceed. GET /api/v1/system/admission has to stay reachable without a
   credential (RoutePolicy.PUBLIC) — see routes/system.py. If this is the one
   deploy that MAKES it public, the old API is what refused: re-run once with
   GHSCI_DRAIN_ALLOW_REFUSED=1."
        fi
        ;;
    esac
    unreachable_polls=$(( unreachable_polls + 1 ))
    if [ "$unreachable_polls" -lt "$UNREACHABLE_POLLS_BEFORE_PROCEEDING" ]; then
      echo "    API unreachable (${unreachable_polls}/${UNREACHABLE_POLLS_BEFORE_PROCEEDING}) — waiting"
      sleep 3
      continue
    fi
    if [ "$unreachable_polls" -eq "$UNREACHABLE_POLLS_BEFORE_PROCEEDING" ]; then
      say "API is not answering — no in-flight requests to drain, continuing"
    fi
    leases=0
  fi
  # Checked either way: a worker outlives the request that started it, so the
  # process table is the signal that survives the API being gone.
  worker_pids="$(pgrep -f 'ghsci\.orchestration\.worker' || true)"
  workers="$(printf '%s\n' "$worker_pids" | grep -c '[0-9]' || true)"
  if [ "${leases:-1}" = "0" ] && [ "${workers:-0}" = "0" ]; then
    break
  fi
  [ "$(date +%s)" -lt "$deadline" ] || die "drain timed out after ${DRAIN_TIMEOUT_S}s
   (leases=${leases:-?} workers=${workers:-?}). Still holding the drain:
$(describe_workers)
   A worker whose PARENT is 1 is an orphan: the API that spawned it is gone, so
   nothing will ever reap it and waiting longer cannot help — kill it by PID and
   re-run. A worker with a live parent and a short ELAPSED is a real run; give it
   room with GHSCI_DRAIN_TIMEOUT_S (the 'drain_timeout_s' input on a manual
   redeploy), or cancel the run and re-run the deploy."
  echo "    leases=${leases:-?} workers=${workers:-0} — waiting"
  sleep 3
done
say "drained"

# The host .env intentionally survives immutable releases, so retired values
# copied from an old production example otherwise override new application
# defaults forever.  Run the CANDIDATE's narrow migration while the old service
# is still healthy: a migration failure aborts before we stop it.  The helper
# upgrades only exact retired defaults and leaves every operator-selected value
# untouched.  This particular migration prevents a stale 12 GiB ceiling from
# killing every indicator task before computation can begin.
say "migrating retired host configuration defaults"
"$TARGET/venv/bin/python" "$TARGET/source/deploy/migrate_host_env.py" \
  "$APP_DIR/.env" || die "host configuration migration failed"

say "stopping services"
sudo systemctl stop ghsci-api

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

# The app's nginx config is repo-owned and lives in its own file so certbot,
# which rewrites the vhost on renewal, can never clobber it — and so installing
# it can never drop a TLS setting. Install it the same way the units are
# installed, for the same reason: config that is only ever applied by hand drifts
# away from the repo, and then the repo lies about production.
#
# Only reload when the file actually changed, and only if nginx accepts it. This
# host also serves other sites, so a reload is not free and a bad config must
# never reach it. A failed install is non-fatal — an operator-managed nginx, or a
# box without the sudoers rule, should not fail a deploy that is otherwise fine —
# but it is LOUD, because the quiet version of this branch cost five weeks.
#
# What happened: deploy/sudoers/ghsci-deploy allowed `install` for the systemd
# path only, so sudo refused this one; `2>/dev/null` swallowed the refusal; the
# warning went to stderr, which on the auto-deploy path is an Actions log nobody
# opens. Every deploy reported success while /etc/nginx/ghsci-app.conf sat frozen
# at the pre-hardening version, still chaining a client-supplied X-Forwarded-For.
# So: keep sudo's actual error, and log to journald as well as stderr, because
# journald is where this box's own monitoring already looks.
NGINX_APP_CONF="$TARGET/source/deploy/nginx/ghsci-app.conf"
if [ -f "$NGINX_APP_CONF" ] && command -v nginx >/dev/null 2>&1; then
  if ! cmp -s "$NGINX_APP_CONF" /etc/nginx/ghsci-app.conf 2>/dev/null; then
    say "installing nginx app config (changed)"
    if install_err="$(sudo install -m 0644 "$NGINX_APP_CONF" /etc/nginx/ 2>&1)"; then
      if sudo nginx -t >/dev/null 2>&1; then
        sudo systemctl reload nginx && say "nginx reloaded"
      else
        die "nginx rejected the new ghsci-app.conf — NOT reloaded, previous
             config still serving. Run 'sudo nginx -t' for the reason."
      fi
    else
      nginx_behind="DEPLOYED NGINX CONFIG IS BEHIND THE REPO: could not install \
/etc/nginx/ghsci-app.conf (${install_err:-no error text}). Grant the rule in \
deploy/sudoers/ghsci-deploy and re-run the deploy; until then production serves \
the older config."
      echo "  !! $nginx_behind" >&2
      if command -v logger >/dev/null 2>&1; then
        logger -t ghsci-switch -p daemon.err "$nginx_behind" || true
      fi
    fi
  fi
fi

say "reloading units and starting"
sudo install -m 0644 "$TARGET/source/deploy/systemd/"*.service "$TARGET/source/deploy/systemd/"*.timer /etc/systemd/system/ 2>/dev/null || true
# The watchdog and monitor units run these from $APP_DIR/deploy, not the release.
chmod 0755 "$APP_DIR/deploy/systemd/"*.sh 2>/dev/null || true
sudo systemctl daemon-reload
sudo systemctl start ghsci-api

# Once the replacement service has been handed to systemd, keeping admission
# blocked no longer protects the old process. Clear the marker before the
# fallible/retryable probes below so an external CI cancellation cannot strand
# production in a permanent "factory reset in progress" state. The EXIT trap
# remains the catch-all for every earlier failure path.
rm -f "$MARKER"

say "health checks"
curl -fsS --retry 30 --retry-delay 2 --retry-connrefused "$API/api/v1/health" >/dev/null || die "health check failed"
curl -fsS --retry 10 --retry-delay 2 "$API/api/v1/ready" >/dev/null || die "readiness check failed"

EXPECTED="$("$TARGET/venv/bin/python" -c \
  'import json,sys; print(json.load(open(sys.argv[1]))["code_version"])' \
  "$TARGET/release-manifest.json")"
REPORTED="$(curl -fsS "$API/api/v1/health" | grep -oE '"code_version":"[^"]*"' | cut -d'"' -f4)"
[ "$REPORTED" = "$EXPECTED" ] \
  || die "health reports code_version '$REPORTED', expected '$EXPECTED' — is release.env loaded?"

say "frontend checks"
# /api/v1/health passes with GHSCI_SERVER__FRONTEND_DIR unset, pointing at an
# empty directory, or pointing at a half-copied build. None of those is a healthy
# deployment, and none is visible from the API's own health endpoint.
# `code <path> [curl args...]`, so a caller that needs a document can ask for one.
code() { local p=$1; shift; curl -s -o /tmp/ghsci-switch-body -w '%{http_code}' "$@" "$API$p"; }
NAV_ACCEPT='Accept: text/html,*/*;q=0.8'
[ "$(code /)" = "200" ] || die "the SPA shell is not being served at /"
INDEX_SHA="$("$TARGET/venv/bin/python" -c \
  'import json,sys; print(json.load(open(sys.argv[1]))["frontend"]["index_html"])' \
  "$TARGET/release-manifest.json")"
[ "$(shasum -a 256 < /tmp/ghsci-switch-body | cut -d' ' -f1)" = "$INDEX_SHA" ] \
  || die "/ served a shell that is not the one this release built"
# A deep link exercises the client-routing fallback, which a bare / does not.
# As a NAVIGATION — see tests/_support/spa.py.
[ "$(code /settings/population -H "$NAV_ACCEPT")" = "200" ] \
  || die "deep links do not resolve"
# An asset the shell actually names — not one we hope exists.
ASSET="$(grep -oE '/_app/immutable/[A-Za-z0-9./_-]+\.js' \
  "$TARGET/web/build/index.html" | head -1)"
[ -n "$ASSET" ] || die "the shell references no immutable asset"
[ "$(code "$ASSET")" = "200" ] || die "the shell's entry asset 404s: $ASSET"
rm -f /tmp/ghsci-switch-body

# cleanup() removes the marker and restarts the watchdog.
echo
echo "switched to $(basename "$TARGET") — code_version $REPORTED"
[ -f "$APP_DIR/.previous-release" ] && echo "rollback with: deploy/switch.sh --rollback"
