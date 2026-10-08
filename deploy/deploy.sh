#!/usr/bin/env bash
# GHSCI deploy — build an immutable release from origin/main, then switch to it.
#
# Run by the self-hosted runner after CI passes on main, and safe to re-run by
# hand — naming the commit CI verified: GHSCI_VERIFIED_SHA=<full sha>. Thin on
# purpose: `release.sh` builds and verifies a candidate without touching
# production, `switch.sh` drains and flips. What each guarantees is documented
# there rather than restated here.
#
# What this replaced, and why. The previous deploy ran `git reset --hard
# origin/main` inside the live tree and reinstalled in place. The running API and
# its in-flight apply workers were importing from that tree, so a deploy during a
# long apply swapped code underneath a process mid-write; and a failed build left
# production sitting on a half-updated checkout with no way back. An immutable
# release plus an atomic symlink flip makes both impossible and turns rollback
# into a flip instead of a re-clone.
#
# One-time migration (this cannot bootstrap itself — the drain barrier cannot
# protect the deploy that introduces it), documented in docs/DEPLOY.md:
#   1. with no run in flight and no worker alive, stop the units;
#   2. `git clone --bare` the repo to /opt/ghsci/source.git;
#   3. run release.sh + switch.sh by hand for the first release;
#   4. set GHSCI_EXECUTOR__ADMISSION_MARKER_PATH in /opt/ghsci/.env.
# After that this script is self-sustaining.
set -euo pipefail

APP_DIR="${GHSCI_APP_DIR:-/opt/ghsci}"
REF="${GHSCI_DEPLOY_REF:-origin/main}"
SRC_REPO="${GHSCI_SOURCE_REPO:-$APP_DIR/source.git}"
KEEP="${GHSCI_KEEP_RELEASES:-3}"
ASSET_STORE="${GHSCI_ASSET_STORE:-$APP_DIR/assets}"
ASSET_KEEP_DAYS="${GHSCI_ASSET_KEEP_DAYS:-14}"

# --------------------------------------------------------------------------
# PULL MODE (ADR 0013): the box converges itself on a promoted commit.
#
#     deploy.sh                      converge to origin/production (the timer)
#     deploy.sh <sha>                deploy one commit on main by hand, e.g. a
#                                    rollback; pauses the timer until resumed
#     deploy.sh --dry-run [<sha>]    print the decision, change nothing
#     ... [--drain-timeout N]        give in-flight work longer than 900 s
#
# Runs as root from ghsci-deploy.service. `production` is moved only by ci.yml's
# promote job, only after every check passed on that commit, and only forward.
# No identity on this box is reachable from GitHub: the only credential is a
# read-only deploy key on root's own mirror. Builds run as the service user
# (runuser), never as root.
#
# The runner path below (GHSCI_VERIFIED_SHA set) is unchanged until the cutover
# completes; then it is deleted.
# --------------------------------------------------------------------------
pull_deploy() {
  local pull_root="${GHSCI_PULL_ROOT:-/var/lib/ghsci-deploy}"
  local repo="$pull_root/source.git" state="$pull_root/state"
  local branch="${GHSCI_DEPLOY_BRANCH:-production}" main="${GHSCI_MAIN_BRANCH:-main}"
  local service_user="${GHSCI_SERVICE_USER:-ghsci}"
  local marker="${GHSCI_ADMISSION_MARKER:-$APP_DIR/.apply-blocked}"
  local dry_run=0 manual="" drain="${GHSCI_DRAIN_TIMEOUT_S:-900}"

  while [ $# -gt 0 ]; do
    case "$1" in
      --dry-run) dry_run=1 ;;
      --drain-timeout) drain="${2:?--drain-timeout needs seconds}"; shift ;;
      -*) echo "unknown option $1" >&2; return 2 ;;
      *) manual="$1" ;;
    esac
    shift
  done
  [ "$(id -u)" -eq 0 ] || { echo "FAIL: pull deploys run as root (ghsci-deploy.service)" >&2; return 1; }

  # One deploy at a time, shared with every other path that touches releases.
  # The timer just tries again next minute; a person is told.
  if [ "${GHSCI_DEPLOY_LOCK_HELD:-}" != "1" ]; then
    exec 9>"$APP_DIR/.deploy.lock"
    if ! flock -n 9; then
      [ -n "$manual" ] && { echo "FAIL: another deploy holds $APP_DIR/.deploy.lock" >&2; return 1; }
      echo "==> another deploy is running; next tick"
      return 0
    fi
    export GHSCI_DEPLOY_LOCK_HELD=1
  fi

  git -C "$repo" fetch --quiet --prune origin \
    "+refs/heads/$main:refs/remotes/origin/$main" || { echo "FAIL: cannot fetch $main" >&2; return 1; }
  if ! git -C "$repo" fetch --quiet origin "+refs/heads/$branch:refs/remotes/origin/$branch" 2>/dev/null; then
    [ -z "$manual" ] && { echo "==> no $branch ref on origin yet; nothing to deploy"; return 0; }
  fi

  local target live=""
  if [ -n "$manual" ]; then
    target="$(git -C "$repo" rev-parse --verify --quiet "$manual^{commit}")" \
      || { echo "FAIL: $manual is not a commit in the mirror" >&2; return 1; }
  else
    target="$(git -C "$repo" rev-parse "origin/$branch^{commit}")"
  fi
  if [ -f "$APP_DIR/current/release-manifest.json" ]; then
    live="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["commit"])' \
      "$APP_DIR/current/release-manifest.json" 2>/dev/null || true)"
  fi
  local recorded_sha="" recorded_phase=""
  if [ -f "$state" ]; then read -r recorded_sha recorded_phase < "$state" || true; fi

  # The decision, in order. Every refusal says what to do instead.
  local decision="deploy"
  if ! git -C "$repo" merge-base --is-ancestor "$target" "origin/$main"; then
    echo "FAIL: $target is not on $main — only commits on $main are deployed" >&2
    return 1
  elif [ "$target" = "$live" ]; then
    decision="live"
  elif [ -z "$manual" ] && [ -n "$live" ] && git -C "$repo" cat-file -e "$live^{commit}" 2>/dev/null \
    && ! git -C "$repo" merge-base --is-ancestor "$live" "$target"; then
    if git -C "$repo" merge-base --is-ancestor "$target" "$live"; then
      decision="behind"
    else
      decision="diverged"
    fi
  elif [ -z "$manual" ] && [ "$recorded_sha" = "$target" ]; then
    case "$recorded_phase" in
      done | failed) decision="attempted" ;;
      retrying) decision="interrupted-twice" ;;
    esac
  fi
  echo "==> live ${live:-none}, target $target ($( [ -n "$manual" ] && echo manual || echo "origin/$branch")): $decision"
  [ "$dry_run" = 1 ] && return 0

  # Holding the lock proves no switch is running, so a marker or a stopped
  # watchdog left behind by a killed deploy is stale. Repairing it every time
  # turns an interrupted deploy into a no-op instead of an outage.
  rm -f "$marker"
  systemctl enable --now ghsci-watchdog.timer 2>/dev/null || echo "  !! could not enable ghsci-watchdog.timer" >&2

  case "$decision" in
    live) printf '%s done\n' "$target" > "$state"; echo "==> already live"; return 0 ;;
    behind) echo "==> live is ahead of $branch (a manual deploy); nothing to do"; return 0 ;;
    diverged)
      echo "FAIL: live $live and $branch $target have diverged; deploy one by hand: deploy.sh <sha>" >&2
      return 1 ;;
    attempted) echo "==> $target was already $recorded_phase; waiting for a newer commit"; return 0 ;;
    interrupted-twice)
      printf '%s failed\n' "$target" > "$state"
      echo "FAIL: deploying $target was interrupted twice; deploy it by hand to retry" >&2
      return 1 ;;
  esac

  if [ -n "$manual" ]; then
    # A person chose a commit, so automation steps aside until they hand it back:
    # otherwise the next tick would "fix" their rollback within a minute.
    systemctl disable --now ghsci-deploy.timer 2>/dev/null || true
    echo "==> automatic deploys PAUSED; resume with: systemctl enable --now ghsci-deploy.timer"
  fi
  if [ "$recorded_sha" = "$target" ] && [ "$recorded_phase" = "started" ]; then
    printf '%s retrying\n' "$target" > "$state"
  else
    printf '%s started\n' "$target" > "$state"
  fi

  local id="" manifest
  # Global, and removed on EXIT: a RETURN trap would also fire when the helper
  # functions below return, deleting the builder mid-deploy.
  PULL_WORK="$(mktemp -d "$pull_root/work.XXXXXX")"
  trap 'rm -rf "${PULL_WORK:-}"' EXIT
  local work="$PULL_WORK"
  chmod 0755 "$work"
  # The candidate's own deploy scripts, extracted by root from the commit itself:
  # root runs nothing a less privileged user could have edited.
  mkdir "$work/builder"
  git -C "$repo" archive "$target" deploy | tar -x -C "$work/builder"

  # A release already built from this commit (a rollback, or a retry after a
  # failed switch) is switched to as is.
  for manifest in "$APP_DIR"/releases/*/release-manifest.json; do
    [ -f "$manifest" ] || continue
    if [ "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("commit",""))' "$manifest")" = "$target" ]; then
      id="$(basename "$(dirname "$manifest")")"
    fi
  done

  if [ -z "$id" ]; then
    # Prune BEFORE building: a disk too full to build on must not block every
    # deploy from now on, which is what pruning only after a success did.
    prune_releases
    id="$(date -u +%Y%m%dT%H%M%SZ)-${target:0:8}"
    git -C "$repo" archive --format=tar "$target" > "$work/source.tar"
    chmod 0644 "$work/source.tar"
    echo "==> Building release $id from $target as $service_user"
    if ! runuser -u "$service_user" -- env \
      GHSCI_SOURCE_TARBALL="$work/source.tar" GHSCI_DEPLOY_LOCK_HELD=1 GHSCI_APP_DIR="$APP_DIR" \
      "$work/builder/deploy/release.sh" "$target" "$id"; then
      printf '%s failed\n' "$target" > "$state"
      echo "FAIL: building $target failed; production is unchanged" >&2
      return 1
    fi
  else
    echo "==> Reusing release $id, already built from $target"
  fi

  echo "==> Switching to $id"
  if ! GHSCI_DRAIN_TIMEOUT_S="$drain" "$work/builder/deploy/switch.sh" "$id"; then
    printf '%s failed\n' "$target" > "$state"
    echo "FAIL: switching to $id failed (switch.sh restores the serving release)" >&2
    return 1
  fi
  printf '%s done\n' "$target" > "$state"
  prune_releases
  collect_assets "$id" "$service_user"
  echo "==> Deployed $id ($target)"
}

# Keep a few releases so a rollback has somewhere to go. Never prune what is
# live or what the previous-release record points at.
prune_releases() {
  local prev live old
  prev="$(cat "$APP_DIR/.previous-release" 2>/dev/null || true)"
  live="$(basename "$(readlink -f "$APP_DIR/current" 2>/dev/null || echo none)")"
  echo "==> Pruning old releases (keeping $KEEP)"
  # Release ids are timestamp-prefixed, so `ls` sorts them correctly.
  # shellcheck disable=SC2012
  ls -1 "$APP_DIR/releases" 2>/dev/null | sort -r | tail -n "+$((KEEP + 1))" | while read -r old; do
    [ "$old" = "$live" ] && continue
    [ "$old" = "$prev" ] && continue
    echo "    removing $old"
    chmod -R u+w "$APP_DIR/releases/$old" 2>/dev/null || true
    rm -rf "${APP_DIR:?}/releases/$old"
  done
}

# Mark-and-sweep of the shared asset store, as the user that owns it.
collect_assets() {
  local id="$1" as_user="${2:-}"
  [ -d "$ASSET_STORE" ] || return 0
  echo "==> Collecting unreferenced frontend assets (grace: ${ASSET_KEEP_DAYS}d)"
  local gc=("$APP_DIR/releases/$id/venv/bin/python" -m ghsci.tools.frontend_assets gc
    "$ASSET_STORE" --releases "$APP_DIR/releases" --keep-days "$ASSET_KEEP_DAYS" --apply)
  if [ -n "$as_user" ]; then runuser -u "$as_user" -- "${gc[@]}"; else "${gc[@]}"; fi
}

if [ -z "${GHSCI_VERIFIED_SHA:-}" ]; then
  pull_deploy "$@"
  exit $?
fi

# ONE lock for the whole sequence: build -> switch -> prune -> asset GC.
#
# release.sh and switch.sh each used to take this lock for themselves, which left
# the gaps between them unguarded. That matters now that assets outlive releases:
# pruning decides which releases are retained and GC marks from exactly that set,
# so a second deploy interleaving between the two phases could collect an asset
# the first is about to publish against. Children see GHSCI_DEPLOY_LOCK_HELD and
# skip their own flock rather than deadlocking on ours.
exec 9>"$APP_DIR/.deploy.lock"
flock -n 9 || { echo "another deploy holds $APP_DIR/.deploy.lock" >&2; exit 1; }
export GHSCI_DEPLOY_LOCK_HELD=1

echo "==> Fetching $REF"
# `git clone --bare` deliberately omits remote.origin.fetch, so a plain
# `git fetch origin` in a bare repo writes only FETCH_HEAD and never creates
# refs/remotes/origin/*. Resolving origin/main then dies with "ambiguous
# argument ... unknown revision", which reads like a missing branch rather than
# a missing refspec. Set it if absent — idempotent, and it makes the bootstrap
# instructions in docs/DEPLOY.md impossible to get subtly wrong.
if ! git -C "$SRC_REPO" config --get remote.origin.fetch >/dev/null 2>&1; then
  echo "    (adding the missing remote-tracking refspec to the bare repo)"
  git -C "$SRC_REPO" config remote.origin.fetch '+refs/heads/*:refs/remotes/origin/*'
fi
git -C "$SRC_REPO" fetch --prune origin
COMMIT="$(git -C "$SRC_REPO" rev-parse "$REF")"

# Ship only what CI passed. CI is the only code gate (ADR 0010, amended
# 2026-10-05) — release.sh runs no tests — so the deploy job in ci.yml hands over
# the commit its own run tested, and this refuses anything else. No verdict at all
# fails closed. A main that has moved past the verdict is not an error: the newer
# commit's own run deploys it, and stopping here is what keeps a re-run of an old
# run from rolling production back.
VERIFIED="${GHSCI_VERIFIED_SHA:-}"
[ -n "$VERIFIED" ] || {
  echo "no CI-verified commit given (GHSCI_VERIFIED_SHA); refusing to ship $COMMIT" >&2
  exit 1
}
if [ "$COMMIT" != "$VERIFIED" ]; then
  echo "==> $REF is at $COMMIT, but CI verified $VERIFIED — nothing to ship"
  exit 0
fi

# Already live? Re-running a deploy must not churn production for nothing — the
# runner retries, and workflow_dispatch exists.
CURRENT="$(readlink -f "$APP_DIR/current" 2>/dev/null || true)"
if [ -n "$CURRENT" ] && [ -f "$CURRENT/release-manifest.json" ]; then
  ACTIVE="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["commit"])' \
    "$CURRENT/release-manifest.json" 2>/dev/null || true)"
  if [ "$ACTIVE" = "$COMMIT" ]; then
    # An externally canceled switch can leave the admission marker behind even
    # though the new release reached health moments later. Holding the deploy
    # lock proves no switch/reset cleanup is currently entitled to the marker;
    # make an idempotent redeploy a repair operation, not a no-op that preserves
    # a production-wide mutation outage.
    rm -f "${GHSCI_ADMISSION_MARKER:-$APP_DIR/.apply-blocked}"
    echo "==> $COMMIT is already live — nothing to do"
    exit 0
  fi
fi

ID="$(date -u +%Y%m%dT%H%M%SZ)-${COMMIT:0:8}"

# Build with the CANDIDATE's builder, not this box's copy — the same rule the
# switch below follows. This script's own directory is $APP_DIR/deploy, which
# switch.sh refreshes only AFTER a successful activation, so a fix to release.sh
# could otherwise never take effect on the deploy that ships it. `git archive`
# rather than a worktree: release.sh makes its own for the full source; this
# needs deploy/ only.
echo "==> Extracting the candidate's deploy scripts"
BUILDER="$(mktemp -d)"
trap 'rm -rf "$BUILDER"' EXIT
git -C "$SRC_REPO" archive "$COMMIT" deploy | tar -x -C "$BUILDER"

echo "==> Building release $ID from $COMMIT"
"$BUILDER/deploy/release.sh" "$COMMIT" "$ID"

# Switch using the CANDIDATE's own script, not this release's: the drain and
# health checks should be the ones the incoming version ships, so a fix to them
# takes effect on the deploy that introduces it.
echo "==> Switching to $ID"
"$APP_DIR/releases/$ID/source/deploy/switch.sh" "$ID"

prune_releases
collect_assets "$ID"

echo "==> Deployed $ID ($COMMIT)"
