#!/usr/bin/env bash
# Point /opt/ghsci/current at a built release and restart. The only script that
# changes what is serving.
#
#     deploy/switch.sh <release-id>      switch to a candidate built by release.sh
#     deploy/switch.sh --rollback        flip back to the previous release
#
# Self-healing: any failure after the API is stopped puts the release that was
# serving back — symlink, unit files and nginx config — restarts it, and still
# exits non-zero so the deploy reports the failure. A new nginx config is
# installed and validated before anything stops, and reloaded only once the new
# release has passed every check.
#
# Never restores or overwrites a database. Rollback is an application-only flip,
# and it is only safe while every migration in the candidate is purely additive:
# migrations apply forward on startup and MigrationRunner refuses on checksum
# mismatch, but nothing reverses them. A migration that REBUILDS OR DROPS a table
# makes symlink rollback unsafe and needs a database restore instead. That is
# now checked rather than remembered: deploy/migration_lint.py flags destructive
# migrations (CI fails an undeclared one; deploy.sh holds a release carrying one
# until approved), and when the candidate applies ANY migration the serving
# release has not, pre-switch-snapshot.sh takes the database's way back after
# the drain and before anything stops. A switch that fails after such a candidate
# started does not roll back at all: the API stays stopped pending recovery
# by an operator (rollback()). A switch BACK past one is refused before anything stops,
# unless GHSCI_ALLOW_DESTRUCTIVE_ROLLBACK=1 says the database is ready for it.
#
# Runs as root, and a release is not root's: the service user builds it, running
# code from every npm and Python package it installs. So root takes only DATA from
# a release (its manifest). The unit files, the nginx config and the deploy scripts
# come from the release's commit, which root extracts from its own mirror; the
# release's own Python runs as the service user.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${GHSCI_APP_DIR:-/opt/ghsci}"
MARKER="${GHSCI_ADMISSION_MARKER:-$APP_DIR/.apply-blocked}"
API="${GHSCI_API_URL:-http://127.0.0.1:8000}"
DRAIN_TIMEOUT_S="${GHSCI_DRAIN_TIMEOUT_S:-900}"
# Validated before anything else runs. It reaches bash arithmetic below, and bash
# evaluates a variable's VALUE as an expression there: `a[$(cmd)]` would run cmd.
case "$DRAIN_TIMEOUT_S" in
  '' | *[!0-9]*)
    echo "FAIL: GHSCI_DRAIN_TIMEOUT_S must be a whole number of seconds, got '$DRAIN_TIMEOUT_S'" >&2
    exit 1
    ;;
esac
# The user the API and its workers run as. The drain counts only THEIR worker
# processes: CI runs on this host too, and its tests spawn the same module.
SERVICE_USER="${GHSCI_SERVICE_USER:-ghsci}"
# Root's own mirror of the repository, the one deploy.sh fetches into.
MIRROR="${GHSCI_PULL_ROOT:-/var/lib/ghsci-deploy}/source.git"
# Present while this script holds the marker up and the watchdog stopped, so
# deploy.sh can tell a killed switch from an operator's own maintenance.
IN_PROGRESS="$APP_DIR/.switch-in-progress"
# The site as visitors reach it; the frontend monitor's variable and default.
PUBLIC="${GHSCI_MONITOR_BASE:-https://ghsci.hpc4ai.unito.it}"
# Overridable only so tests can point them at a scratch tree.
SYSTEMD_DIR="${GHSCI_SYSTEMD_DIR:-/etc/systemd/system}"
NGINX_DIR="${GHSCI_NGINX_DIR:-/etc/nginx}"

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

# Before installing the EXIT trap, which would re-enable the watchdog.
HOLD="$APP_DIR/.recovery-required"
RECOVERY=0
if [ -e "$HOLD" ]; then
  [ "${1:-}" = --rollback ] && [ "${GHSCI_ALLOW_DESTRUCTIVE_ROLLBACK:-}" = 1 ] \
    || die "$HOLD exists. See docs/DEPLOY.md, Restoring the database."
  RECOVERY=1
fi

# The watchdog sends the box's liveness heartbeat (ghsci-heartbeat.sh) and is
# stopped from the drain until this script exits — fifteen minutes by default,
# hours with --drain-timeout. Without a stand-in, every long deploy would read
# as the box going down. So while the watchdog is paused this keeps the
# heartbeat going, saying a deploy is in progress, and stops with the script:
# cleanup() kills it, and it also checks for its parent every 20 s, so even a
# SIGKILLed switch cannot leave it pinging for a box nobody is watching.
HEARTBEAT="$SCRIPT_DIR/systemd/ghsci-heartbeat.sh"
KEEPALIVE_PID=""
start_keepalive() {
  [ -x "$HEARTBEAT" ] && "$HEARTBEAT" configured liveness || return 0
  local parent=$$ what
  what="deploy in progress: switch.sh to ${TARGET##*/}; the watchdog is paused"
  (
    trap - EXIT INT
    # The sleep runs in the background so TERM interrupts `wait` at once and
    # takes the sleep with it, rather than leaving it orphaned for 20 s.
    sleeper=""
    trap 'if [ -n "$sleeper" ]; then kill "$sleeper" 2>/dev/null; fi; exit 0' TERM
    while kill -0 "$parent" 2>/dev/null; do
      "$HEARTBEAT" ok liveness "$what"
      sleep 20 &
      sleeper=$!
      wait "$sleeper"
    done
  ) 9>&- >/dev/null 2>&1 &
  KEEPALIVE_PID=$!
}
stop_keepalive() {
  if [ -n "${KEEPALIVE_PID:-}" ]; then
    kill "$KEEPALIVE_PID" 2>/dev/null || true
    wait "$KEEPALIVE_PID" 2>/dev/null || true
    KEEPALIVE_PID=""
  fi
}

# What is serving now, captured before anything changes: it is what a failed
# switch restores. Resolved to the real release directory: `current` is the very
# symlink this script repoints.
LIVE_DIR="$(readlink -f "$APP_DIR/current" 2>/dev/null || true)"
PREVIOUS="${LIVE_DIR##*/}"
OLD_PREVIOUS_RECORD="$(cat "$APP_DIR/.previous-release" 2>/dev/null || true)"
SWITCHING=0       # 1 from the moment the API is stopped until the new release passes
NGINX_INSTALLED=0 # 1 while a candidate nginx file is on disk
NGINX_APP_INSTALLED=0      # 1 when that includes ghsci-app.conf
NGINX_LIMITS_WAS_ABSENT=0  # 1 when this run put the first ghsci-limits.conf there
NGINX_RELOADED=0  # 1 once nginx is actually serving it
BODY=""
# Root's own scratch folder: `deploy/` as the target's commit has it, and in
# `replaced/` the host files this switch overwrites, for a failure to put back.
OWN=""

# Copy a folder's unit files into place. Fatal on failure: a refused install used
# to be swallowed here, leaving the units behind the release that was serving.
install_units() {
  local f units=()
  for f in "$1"/*.service "$1"/*.timer; do
    [ -e "$f" ] && units+=("$f")
  done
  [ "${#units[@]}" -gt 0 ] || return 0
  sudo install -m 0644 "${units[@]}" "$SYSTEMD_DIR/"
}

# Put back the nginx app config that was installed. Nginx only reads
# it on reload, so before NGINX_RELOADED this just keeps the next reload (certbot
# renewals reload too, and this host serves other sites) on a config that works.
restore_nginx() {
  [ "${NGINX_INSTALLED:-0}" = 1 ] || return 0
  NGINX_INSTALLED=0
  local replaced_conf="$OWN/replaced/ghsci-app.conf"
  if [ "${NGINX_APP_INSTALLED:-0}" = 1 ]; then
    NGINX_APP_INSTALLED=0
    if [ -f "$replaced_conf" ]; then
      sudo install -m 0644 "$replaced_conf" "$NGINX_DIR/" \
        || echo "  !! could not restore $NGINX_DIR/ghsci-app.conf" >&2
    else
      echo "  !! no previous ghsci-app.conf to restore; the candidate's stays installed" >&2
    fi
  fi
  # The limits file, after the app config that names its zones. One that was
  # there and did not change in this run is left: the restored ghsci-app.conf
  # names its zones. Only a file this run was the first to install is deleted.
  local limits="$NGINX_DIR/conf.d/ghsci-limits.conf"
  if [ -f "$OWN/replaced/ghsci-limits.conf" ]; then
    sudo install -m 0644 "$OWN/replaced/ghsci-limits.conf" "$NGINX_DIR/conf.d/" \
      || echo "  !! could not restore $limits" >&2
  elif [ "${NGINX_LIMITS_WAS_ABSENT:-0}" = 1 ]; then
    sudo rm -f "$limits" || echo "  !! could not remove $limits" >&2
  fi
  NGINX_LIMITS_WAS_ABSENT=0
  if [ "${NGINX_RELOADED:-0}" = 1 ]; then
    { sudo nginx -t >/dev/null 2>&1 && sudo systemctl reload nginx; } \
      || echo "  !! nginx did not reload the restored config — check 'sudo nginx -t'" >&2
  fi
}

# Undo a switch that failed after the API was stopped. Never exits and never
# dies: it runs inside the EXIT trap, and the original failure is what the
# deploy must report.
rollback() {
  # A failed restore must never restart the release that damaged the schema.
  if [ "$RECOVERY" = 1 ] || { [ "${DESTRUCTIVE:-0}" = 1 ] && [ "${CANDIDATE_STARTED:-0}" = 1 ]; }; then
    # A runtime mask loses to the unit installed in /etc. Publish the
    # persistent start condition before stopping. Reuse the existing file.
    RECOVERY=1
    local msg
    msg="SWITCH FAILED during a destructive migration or recovery of $(basename "$TARGET"): NOT rolling back to ${PREVIOUS:-the previous release}. Recovery required ($HOLD). See docs/DEPLOY.md, Restoring the database."
    if ! mv "$IN_PROGRESS" "$HOLD"; then
      msg="$msg CRITICAL: could not install recovery hold. Prevent restarts manually."
    fi
    if ! sudo systemctl stop ghsci-api || [ "$(systemctl show -p ActiveState --value ghsci-api)" != inactive ]; then
      msg="$msg CRITICAL: API stop not confirmed. Verify before restore."
    fi
    echo "  !! $msg" >&2
    logger -t ghsci-switch -p daemon.crit "$msg" 2>/dev/null || true
    return 0
  fi
  echo "==> SWITCH FAILED after the API was stopped — restoring ${PREVIOUS:-the previous release}" >&2
  if [ -n "$LIVE_DIR" ] && [ -d "$LIVE_DIR" ]; then
    ln -sfn "$LIVE_DIR" "$APP_DIR/current.tmp" && mv -T "$APP_DIR/current.tmp" "$APP_DIR/current" \
      || echo "  !! could not point current back at $LIVE_DIR" >&2
    if [ -n "$OLD_PREVIOUS_RECORD" ]; then
      printf '%s\n' "$OLD_PREVIOUS_RECORD" > "$APP_DIR/.previous-release"
    else
      rm -f "$APP_DIR/.previous-release"
    fi
    install_units "$OWN/replaced" || echo "  !! could not restore the previous unit files" >&2
    sudo systemctl daemon-reload || true
  else
    echo "  !! nothing was serving before this switch; restarting what is there" >&2
  fi
  restore_nginx
  sudo systemctl restart ghsci-api || true
  if curl -fsS -m 10 --retry 30 --retry-delay 2 --retry-connrefused "$API/api/v1/health" >/dev/null 2>&1; then
    echo "==> rolled back: ${PREVIOUS:-the previous release} is serving again" >&2
  else
    echo "  !! ROLLBACK DID NOT COME BACK HEALTHY — manual recovery needed (docs/DEPLOY.md)" >&2
  fi
}

# The marker blocks every apply on the box. Remove it on EVERY exit path,
# including failure — a deploy that aborts mid-drain and leaves the marker behind
# has silently taken the system down, and the failure that caused it will be the
# thing everyone looks at instead.
#
# A failure also undoes what this run changed: the whole switch once the API is
# down, or just the nginx file when it failed earlier.
cleanup() {
  rc=$?
  if [ "$rc" -ne 0 ]; then
    if [ "${SWITCHING:-0}" = 1 ]; then
      rollback
    elif [ "${NGINX_INSTALLED:-0}" = 1 ]; then
      restore_nginx
    fi
  fi
  rm -f "$MARKER"
  if [ -n "${BODY:-}" ]; then rm -f "$BODY"; fi
  if [ -n "${OWN:-}" ]; then rm -rf "$OWN"; fi
  stop_keepalive
  if [ "$RECOVERY" = 1 ]; then return 0; fi
  # `enable --now` rather than `start`: the timer must also survive a reboot, and
  # a watchdog that is merely running is one systemctl daemon-reload from gone.
  #
  # Still `|| true` — cleanup runs on every exit path including failure, and a
  # hard error here would mask the real one. But it must not be SILENT: a
  # refused sudo once swallowed this and left the box with no API liveness
  # protection, looking like a completely successful deploy. Verify and shout,
  # because nothing else checks.
  sudo systemctl enable --now ghsci-watchdog.timer 2>/dev/null || true
  if ! systemctl is-active --quiet ghsci-watchdog.timer; then
    echo "  !! WARNING: ghsci-watchdog.timer is NOT running." >&2
    echo "     The API has no liveness watchdog — a wedged event loop will stay" >&2
    echo "     wedged. Start it: sudo systemctl enable --now ghsci-watchdog.timer" >&2
  fi
  if [ -n "${IN_PROGRESS:-}" ]; then rm -f "$IN_PROGRESS"; fi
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
# this runs on whatever bash the box has. Being explicit does not rely on it.
#
# This narrows the window; it does not close it. SIGKILL cannot be trapped, so a
# hard-killed run still strands the marker — which is why deploy.sh repairs it on
# the next run when it finds $IN_PROGRESS.
trap 'exit 130' INT
trap 'exit 143' TERM

if [ "${1:-}" = "--rollback" ]; then
  PREV="$(cat "$APP_DIR/.previous-release" 2>/dev/null || true)"
  [ -n "$PREV" ] || die "no .previous-release recorded"
  # Root switches to what this names, so it must name a release and nothing else.
  case "$PREV" in
    */* | .*) die ".previous-release does not hold a release id: '$PREV'" ;;
  esac
  TARGET="$APP_DIR/releases/$PREV"
else
  ID="${1:?usage: switch.sh <release-id> | --rollback}"
  TARGET="$APP_DIR/releases/$ID"
fi
# The name reaches SQL (pre-switch-snapshot.sh) and paths root writes to.
[[ "${TARGET##*/}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || die "not a release id: '${TARGET##*/}'"
[ -d "$TARGET" ] || die "$TARGET does not exist"
[ -f "$TARGET/release-manifest.json" ] || die "$TARGET has no manifest (build incomplete?)"

# Going back: the serving release ran destructive migrations the target does not
# have, so the target would start on a schema that lost something it uses. The
# deploy gate asks the same question of a NEWER release; here it is asked in
# reverse. Refused before anything stops, unless a person says the database is
# ready for the target.
if [ -n "$LIVE_DIR" ] && [ -f "$SCRIPT_DIR/migration_lint.py" ]; then
  GONE_RC=0
  GONE="$(python3 "$SCRIPT_DIR/migration_lint.py" compare --candidate "$LIVE_DIR" \
    --live "$TARGET" --fail-on-destructive)" || GONE_RC=$?
  if [ "$GONE_RC" -eq 3 ]; then
    GONE="$(python3 -I -c 'import json,sys; print(", ".join(sorted(json.loads(sys.argv[1])["new_destructive"])))' "$GONE")"
    # Nothing has changed yet, so there is nothing to clean up, and cleanup()
    # starts the watchdog: in the middle of a database restore that would bring
    # the serving release back up, to migrate the restored database again.
    [ "${GHSCI_ALLOW_DESTRUCTIVE_ROLLBACK:-}" = 1 ] || { trap - EXIT; die \
      "$PREVIOUS ran destructive migrations that $(basename "$TARGET") does not know: $GONE.
   Restore the database to before them first (docs/DEPLOY.md, 'Restoring the database'),
   or read them and decide the older release can run without what they removed. Then
   repeat with: sudo GHSCI_ALLOW_DESTRUCTIVE_ROLLBACK=1 deploy/switch.sh $(basename "$TARGET")"; }
    echo "  !! going back past destructive migrations, as asked: $GONE" >&2
  fi
fi

# `manifest <Python expression over doc>`. The host's python3, isolated (-I) so
# that a module lying in the current directory is not imported.
manifest() {
  python3 -I -c "import json, sys
doc = json.load(open(sys.argv[1]))
print($1)" "$TARGET/release-manifest.json"
}

say "extracting the release's deploy scripts from root's mirror"
COMMIT="$(manifest 'doc.get("commit", "")')" || die "cannot read the manifest of $TARGET"
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || die "the manifest of $TARGET names no commit"
# The manifest is the service user's word, and an older commit's scripts can be
# less safe than these. So it must agree with what deploy.sh built, and with the id
# a person or root's own record gave: release ids end in their commit.
[ "${GHSCI_SWITCH_COMMIT:-$COMMIT}" = "$COMMIT" ] \
  || die "$TARGET was built from $COMMIT, not from $GHSCI_SWITCH_COMMIT"
git -C "$MIRROR" merge-base --is-ancestor "$COMMIT" "refs/remotes/origin/${GHSCI_MAIN_BRANCH:-main}" 2>/dev/null \
  || die "$COMMIT is not on main in $MIRROR. Nothing was changed"
[[ "${TARGET##*/}" == *-"${COMMIT:0:8}" ]] \
  || die "$TARGET says it was built from $COMMIT, which its name does not"
# systemd opens this file as root: a link or a pipe there would be followed.
if [ -L "$TARGET/release.env" ] || { [ -e "$TARGET/release.env" ] && [ ! -f "$TARGET/release.env" ]; }; then
  die "$TARGET/release.env is not a regular file"
fi
OWN="$(mktemp -d)"
mkdir "$OWN/replaced"
git -C "$MIRROR" archive "$COMMIT" deploy | tar -x -C "$OWN" \
  || die "could not extract the deploy scripts of $COMMIT"

say "re-verifying artifact hashes against the manifest"
# Recomputed here, immediately before the flip. Recording a hash at build time
# verifies nothing; the COMPARISON is the check, and it belongs as close to the
# switch as possible so anything that altered the tree in between is caught.
python3 -I - "$TARGET" <<'PY' || die "artifact hash mismatch"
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
FRONTEND_RUNTIME="$(manifest 'doc.get("frontend_runtime", "node")')"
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
  SUPPORTS_AUTH="$(manifest '"yes" if doc.get("supports_auth_enforcement") else "no"')"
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
#
# As the service user, which owns the store: this is the release's own code. Root
# published here once, so what it left is handed over first.
mkdir -p "$ASSET_STORE"
chown -hR "$SERVICE_USER" "$ASSET_STORE/"
# A session of its own and no stdin, so that it cannot type into root's terminal;
# and not the deploy lock, which a process it leaves behind would keep.
as_service() { setsid -w runuser -u "$SERVICE_USER" -- "$@" </dev/null 9>&-; }
as_service "$TARGET/venv/bin/python" -m ghsci.tools.frontend_assets publish \
    "$TARGET/web/build" "$ASSET_STORE" \
    --manifest "$TARGET/release-manifest.json" || die "asset publication failed"
as_service "$TARGET/venv/bin/python" -m ghsci.tools.frontend_assets verify-store \
    "$ASSET_STORE" --manifest "$TARGET/release-manifest.json" \
    || die "asset store cannot serve this release"

# gzip_static is NOT compiled into every nginx (unlike plain gzip). Without it the
# precompressed .gz files are dead weight and every asset ships raw — an 885 KiB
# first load becomes 2954 KiB. Fail here rather than let an operator discover it
# from a flame graph.
if command -v nginx >/dev/null 2>&1; then
  grep -q -- '--with-http_gzip_static_module' <<<"$(nginx -V 2>&1)" \
    || die "nginx lacks http_gzip_static_module — rebuild it or drop gzip_static
            from deploy/nginx/ghsci-app.conf before switching"
fi

# The app's nginx config is repo-owned and lives in its own file so certbot,
# which rewrites the vhost on renewal, can never clobber it — and so installing
# it can never drop a TLS setting. Config that is only ever applied by hand drifts
# away from the repo, and then the repo lies about production.
#
# Installed and VALIDATED here, before admission is blocked or anything stops: a
# config nginx rejects must fail the deploy while the old release is still
# serving, and must not be left on disk for the next reload — certbot renewals
# reload nginx, and this host serves other sites. The reload itself waits until
# the new release has passed every check (end of this script).
#
# A refused install stays non-fatal — an operator-managed nginx should not fail
# a deploy that is otherwise fine — but it is LOUD, because the quiet version of
# this branch cost five weeks: the old deploy user's sudo rules allowed `install`
# for the systemd path only, sudo refused this one, `2>/dev/null` swallowed the
# refusal, and every deploy reported success while /etc/nginx/ghsci-app.conf sat
# frozen at the pre-hardening version, still chaining a client-supplied
# X-Forwarded-For. So: keep the actual error, and log to journald as well as
# stderr.
#
# Two files, one gate. ghsci-limits.conf (http level, in conf.d/) defines the
# zones ghsci-app.conf names, so the pair is installed when EITHER differs and
# checked by one `nginx -t`: the limits file first, and ghsci-app.conf only if
# that worked, or nginx would be left with a config naming zones it lacks. A
# release without a limits file (an older one, on a rollback to it) installs
# ghsci-app.conf alone and leaves the installed zones where they are.
# conf.d/ is not created here: whether nginx.conf includes it is the host's.
NGINX_APP_CONF="$OWN/deploy/nginx/ghsci-app.conf"
NGINX_LIMITS_CONF="$OWN/deploy/nginx/ghsci-limits.conf"
NGINX_LIMITS_DEST="$NGINX_DIR/conf.d/ghsci-limits.conf"
nginx_behind() {
  local text="DEPLOYED NGINX CONFIG IS BEHIND THE REPO: could not install \
$1 (${2:-no error text}). Fix that and re-run \
the deploy; until then production serves the older config."
  echo "  !! $text" >&2
  if command -v logger >/dev/null 2>&1; then
    logger -t ghsci-switch -p daemon.err "$text" || true
  fi
}
if [ -f "$NGINX_APP_CONF" ] && command -v nginx >/dev/null 2>&1; then
  app_differs=0 limits_differ=0
  cmp -s "$NGINX_APP_CONF" "$NGINX_DIR/ghsci-app.conf" 2>/dev/null || app_differs=1
  if [ -f "$NGINX_LIMITS_CONF" ]; then
    cmp -s "$NGINX_LIMITS_CONF" "$NGINX_LIMITS_DEST" 2>/dev/null || limits_differ=1
  fi
  if [ "$app_differs" = 1 ] || [ "$limits_differ" = 1 ]; then
    say "installing and validating the nginx app config (changed)"
    limits_ok=1
    if [ "$limits_differ" = 1 ]; then
      limits_was_absent=1
      if [ -f "$NGINX_LIMITS_DEST" ]; then
        cp "$NGINX_LIMITS_DEST" "$OWN/replaced/"
        limits_was_absent=0
      fi
      if install_err="$(sudo install -m 0644 "$NGINX_LIMITS_CONF" "$NGINX_DIR/conf.d/" 2>&1)"; then
        NGINX_INSTALLED=1
        NGINX_LIMITS_WAS_ABSENT="$limits_was_absent"
      else
        limits_ok=0
        nginx_behind "$NGINX_LIMITS_DEST" "$install_err"
      fi
    fi
    if [ "$limits_ok" = 1 ] && [ "$app_differs" = 1 ]; then
      if [ -f "$NGINX_DIR/ghsci-app.conf" ]; then cp "$NGINX_DIR/ghsci-app.conf" "$OWN/replaced/"; fi
      if install_err="$(sudo install -m 0644 "$NGINX_APP_CONF" "$NGINX_DIR/" 2>&1)"; then
        NGINX_INSTALLED=1
        NGINX_APP_INSTALLED=1
      else
        nginx_behind "$NGINX_DIR/ghsci-app.conf" "$install_err"
        # Not the limits file without the config it was written for.
        restore_nginx
      fi
    fi
    if [ "$NGINX_INSTALLED" = 1 ]; then
      nginx_err="$(sudo nginx -t 2>&1)" || die "nginx rejected the new ghsci-app.conf or ghsci-limits.conf.
   Nothing was stopped and the previous files are put back. nginx -t said:
$nginx_err"
    fi
  fi
fi

say "blocking admission and stopping the watchdog"
# Watchdog FIRST. ghsci-watchdog.sh restarts the API when its DB probe hangs;
# restarting it mid-switch would bring up a process against a half-flipped tree.
# The service too: stopping the timer leaves a run already under way.
: > "$IN_PROGRESS"
sudo systemctl stop ghsci-watchdog.timer ghsci-watchdog.service
start_keepalive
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

# Three signals, because none alone is sufficient:
#   1. the API's own lease count   — in-flight mutating requests
#   2. the API's executing count   — phases it runs, including the report phase,
#      which runs INSIDE the API and so has no process for (3) to find, and a
#      phase whose worker has exited but whose output is still publishing
#   3. the process table           — a worker outlives the request that started
#      it, and survives the API being gone
#
# While the marker is up the API starts no new phase (the workflow engine
# leaves it pending; the next process starts it), so a run between two phases
# drains here instead of losing its next phase to the restart. Missing (2), a
# deploy passed this gate in the gap between indicators and report and stopped
# the API one second into the report.
#
# Zero is required on two polls in a row: a phase admitted just before the
# marker went up is counted within a moment, not within the same instant.
deadline=$(( $(date +%s) + DRAIN_TIMEOUT_S ))
quiet_polls=0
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
  if admission="$(curl -fsS -m 10 "$API/api/v1/system/admission" 2>/dev/null)"; then
    unreachable_polls=0
    blocked="$(printf '%s' "$admission" | grep -oE '"blocked":(true|false)' | cut -d: -f2)"
    # Reachable but blind to the marker is a REAL misconfiguration — the API
    # would keep admitting work while we tear the tree out from under it.
    [ "$blocked" = "true" ] || die "API does not see the marker at $MARKER — is admission_marker_path configured?"
    leases="$(printf '%s' "$admission" | grep -oE '"shared_lease_count":[0-9]+' | cut -d: -f2)"
    # Absent from an API older than the field: 0, the drain's view before it.
    executing="$(printf '%s' "$admission" | grep -oE '"executing":[0-9]+' | cut -d: -f2 || true)"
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
    probe_status="$(curl -s -m 10 -o /dev/null -w '%{http_code}' \
      "$API/api/v1/system/admission" 2>/dev/null || echo 000)"
    case "$probe_status" in
      401|403)
        die "the admission probe was REFUSED (HTTP $probe_status), not unanswered.
   The drain cannot see in-flight leases or the admission marker, so it must not
   proceed. GET /api/v1/system/admission has to stay reachable without a
   credential (RoutePolicy.PUBLIC) — see routes/system.py."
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
    executing=0
  fi
  # Checked either way: a worker outlives the request that started it, so the
  # process table is the signal that survives the API being gone. Only the
  # service user's: CI runs on this host and its tests spawn the same module, and
  # counting those held production deploys hostage to a test run.
  worker_pids="$(pgrep -u "$SERVICE_USER" -f 'ghsci\.orchestration\.worker' || true)"
  workers="$(printf '%s\n' "$worker_pids" | grep -c '[0-9]' || true)"
  if [ "${leases:-1}" = "0" ] && [ "${workers:-0}" = "0" ] && [ "${executing:-0}" = "0" ]; then
    quiet_polls=$(( quiet_polls + 1 ))
    [ "$quiet_polls" -lt 2 ] || break
  else
    quiet_polls=0
  fi
  # 75 (EX_TEMPFAIL), not 1: nothing is wrong with the release, so deploy.sh
  # tries it again later instead of giving up on the commit.
  [ "$(date +%s)" -lt "$deadline" ] || { echo "FAIL: drain timed out after ${DRAIN_TIMEOUT_S}s
   (leases=${leases:-?} executing=${executing:-?} workers=${workers:-?}). Still holding the drain:
$(describe_workers)
   A worker whose PARENT is 1 is an orphan: the API that spawned it is gone, so
   nothing will ever reap it and waiting longer cannot help — kill it by PID and
   re-run. A worker with a live parent and a short ELAPSED is a real run; give it
   room with GHSCI_DRAIN_TIMEOUT_S (deploy.sh <sha> --drain-timeout N on a
   manual redeploy), or cancel the run and re-run the deploy." >&2; exit 75; }
  echo "    leases=${leases:-?} executing=${executing:-0} workers=${workers:-0} — waiting"
  sleep 3
done
say "drained"

# The database's way back, taken now: quiesced, and still on the serving
# release's schema. A candidate with new migrations gets an incremental backup
# and a named restore point when off-host backups are configured, and a loud
# warning when they are not. A snapshot that fails stops the switch HERE, while
# the serving release is still up — a release that cannot be undone does not
# ship without its way back. GHSCI_PRE_SWITCH_SNAPSHOT=skip overrides (loudly).
if [ -x "$SCRIPT_DIR/pre-switch-snapshot.sh" ]; then
  "$SCRIPT_DIR/pre-switch-snapshot.sh" "$TARGET" "$LIVE_DIR" \
    || die "no pre-switch snapshot, so no switch. The serving release was never stopped."
fi

# The host .env intentionally survives immutable releases, so retired values
# copied from an old production example otherwise override new application
# defaults forever.  Run the CANDIDATE's narrow migration while the old service
# is still healthy: a migration failure aborts before we stop it.  The helper
# upgrades only exact retired defaults and leaves every operator-selected value
# untouched.  This particular migration prevents a stale 12 GiB ceiling from
# killing every indicator task before computation can begin.
say "migrating retired host configuration defaults"
python3 -I "$OWN/deploy/migrate_host_env.py" \
  "$APP_DIR/.env" || die "host configuration migration failed"

# Whether the candidate brings destructive migrations the serving release has
# not run: then a failure after it started is not rolled back (rollback()).
DESTRUCTIVE=0
if [ -n "$LIVE_DIR" ] && [ -f "$SCRIPT_DIR/migration_lint.py" ]; then
  python3 "$SCRIPT_DIR/migration_lint.py" compare --candidate "$TARGET" \
    --live "$LIVE_DIR" --fail-on-destructive >/dev/null || DESTRUCTIVE=1
fi

for unit in "$OWN"/deploy/systemd/*.service "$OWN"/deploy/systemd/*.timer; do
  installed="$SYSTEMD_DIR/$(basename "$unit")"
  if [ -f "$installed" ]; then cp "$installed" "$OWN/replaced/"; fi
done

# Keep the hold independent of the release's unit, including a restore to
# an older unit. The normal daemon-reload below picks up this drop-in.
if [ "$DESTRUCTIVE" = 1 ] || [ "$RECOVERY" = 1 ]; then
  printf '[Unit]\nConditionPathExists=!/opt/ghsci/.recovery-required\n' > "$OWN/ghsci-recovery.conf"
  sudo mkdir -p "$SYSTEMD_DIR/ghsci-api.service.d"
  sudo install -m 0644 "$OWN/ghsci-recovery.conf" "$SYSTEMD_DIR/ghsci-api.service.d/"
fi

# From the stop on, any failure puts the serving release back (rollback(), via
# the EXIT trap): before this, a failed health check left a broken release live
# with the watchdog restarting it forever.
SWITCHING=1
say "stopping services"
sudo systemctl stop ghsci-api

say "switching current -> $(basename "$TARGET")"
# ln then `mv -T` — atomic rename, so `current` is never briefly absent. A
# non-atomic rm+ln leaves a window in which a starting service resolves nothing.
ln -sfn "$TARGET" "$APP_DIR/current.tmp"
mv -T "$APP_DIR/current.tmp" "$APP_DIR/current"
# Keep a failed restore retry pointed at the approved target, never at
# the destructive release. Retire that pointer only after verification.
if [ "$RECOVERY" = 0 ] && [ -n "$PREVIOUS" ] && [ "$PREVIOUS" != "$(basename "$TARGET")" ]; then
  printf '%s\n' "$PREVIOUS" > "$APP_DIR/.previous-release"
fi

say "installing units and starting"
install_units "$OWN/deploy/systemd" || die "could not install the release's unit files into $SYSTEMD_DIR"
sudo systemctl daemon-reload
# Only release a recovery hold once current and the units point at the
# operator-approved target. Any failure until verification re-arms it.
if [ "$RECOVERY" = 1 ]; then rm "$HOLD"; fi
CANDIDATE_STARTED=1
sudo systemctl start ghsci-api

# Once the replacement service has been handed to systemd, keeping admission
# blocked no longer protects the old process. Clear the marker before the
# fallible/retryable probes below so an external CI cancellation cannot strand
# production in a permanent "factory reset in progress" state. The EXIT trap
# remains the catch-all for every earlier failure path.
rm -f "$MARKER"

say "health checks"
curl -fsS -m 10 --retry 30 --retry-delay 2 --retry-connrefused "$API/api/v1/health" >/dev/null || die "health check failed"
curl -fsS -m 10 --retry 10 --retry-delay 2 "$API/api/v1/ready" >/dev/null || die "readiness check failed"

EXPECTED="$(manifest 'doc["code_version"]')"
REPORTED="$(curl -fsS -m 10 "$API/api/v1/health" | grep -oE '"code_version":"[^"]*"' | cut -d'"' -f4)"
[ "$REPORTED" = "$EXPECTED" ] \
  || die "health reports code_version '$REPORTED', expected '$EXPECTED' — is release.env loaded?"

say "frontend checks"
# /api/v1/health passes with GHSCI_SERVER__FRONTEND_DIR unset, pointing at an
# empty directory, or pointing at a half-copied build. None of those is a healthy
# deployment, and none is visible from the API's own health endpoint.
# `code <path> [curl args...]`, so a caller that needs a document can ask for one.
# The body goes to a private temp file: a fixed /tmp path can be pre-created by
# any other user on this host, CI included.
BODY="$(mktemp)"
code() { local p=$1; shift; curl -s -m 30 -o "$BODY" -w '%{http_code}' "$@" "$API$p"; }
NAV_ACCEPT='Accept: text/html,*/*;q=0.8'
[ "$(code /)" = "200" ] || die "the SPA shell is not being served at /"
INDEX_SHA="$(manifest 'doc["frontend"]["index_html"]')"
[ "$(shasum -a 256 < "$BODY" | cut -d' ' -f1)" = "$INDEX_SHA" ] \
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

# Only now does nginx pick up the config validated before the drain: a reload
# is the one step that reaches the other sites this host serves.
if [ "$NGINX_INSTALLED" = 1 ]; then
  sudo systemctl reload nginx || die "nginx did not reload the new nginx files"
  NGINX_RELOADED=1
  say "nginx reloaded"
  # Every check above asked the API directly. `nginx -t` passes a config that
  # proxies to the wrong place, so ask once through nginx while a failure still
  # rolls back. Retried: old nginx workers answer for a moment after a reload.
  PUBLIC_HOST="${PUBLIC#*://}"
  curl -fsS -m 10 --retry 5 --retry-delay 2 --retry-all-errors \
    --resolve "${PUBLIC_HOST%%/*}:443:127.0.0.1" "$PUBLIC/api/v1/health" \
    | grep -F "\"code_version\":\"$EXPECTED\"" >/dev/null \
    || die "nginx does not serve this release at $PUBLIC with the new ghsci-app.conf"
fi

# The new release has passed every check: nothing after this point rolls back.
SWITCHING=0
if [ "$RECOVERY" = 1 ]; then rm -f "$APP_DIR/.previous-release"; fi
RECOVERY=0
NGINX_INSTALLED=0

# The entrypoint ghsci-deploy.service executes is $APP_DIR/deploy/deploy.sh, a
# COPY — nothing refreshed it, so a fix to any deploy script shipped in a release
# but never reached the box, and the next deploy ran the old code. (That is how
# a missing git refspec in deploy.sh survived being fixed.) Sync it from the
# release now live, and only once it has passed: root's watchdog executes these
# files, so a failed switch must not leave the failed release's copies behind.
# Copied beside the live tree first and swapped in, so a failed copy never
# leaves the box without them.
say "syncing $APP_DIR/deploy from the activated release"
rm -rf "$APP_DIR/deploy.new" "$APP_DIR/deploy.prev"
cp -a "$OWN/deploy" "$APP_DIR/deploy.new" \
  || die "could not copy the deploy scripts; $APP_DIR/deploy still holds the previous ones"
# Readable by all: ghsci-frontend-monitor.service runs its script from here as the
# service user.
chmod -R u+w,go-w,a+rX "$APP_DIR/deploy.new"
# root:root: ghsci-deploy.service and the watchdog run these as root, so no
# other user may own them.
chown -R root:root "$APP_DIR/deploy.new"
# The watchdog and monitor units run these from $APP_DIR/deploy, not the release.
chmod 0755 "$APP_DIR/deploy.new/systemd/"*.sh 2>/dev/null || true
if [ -d "$APP_DIR/deploy" ]; then mv "$APP_DIR/deploy" "$APP_DIR/deploy.prev"; fi
mv "$APP_DIR/deploy.new" "$APP_DIR/deploy"
rm -rf "$APP_DIR/deploy.prev"

# cleanup() removes the marker and restarts the watchdog.
echo
echo "switched to $(basename "$TARGET") — code_version $REPORTED"
if [ -f "$APP_DIR/.previous-release" ]; then echo "rollback with: deploy/switch.sh --rollback"; fi
