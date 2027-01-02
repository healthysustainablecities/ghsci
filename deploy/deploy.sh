#!/usr/bin/env bash
# GHSCI deploy — the box converges itself on the promoted commit (ADR 0013).
#
#     deploy.sh                      converge to origin/production (the timer)
#     deploy.sh <sha>                deploy one commit on main by hand, e.g. a
#                                    rollback; pauses the timer until resumed
#     deploy.sh --dry-run [<sha>]    print the decision, change nothing
#     ... [--drain-timeout N]        give in-flight work longer than 900 s
#     ... [--approve-destructive <sha>]  ship the release HELD for <sha>
#                                    because it brings a destructive migration
#
# A release whose new migrations are destructive (deploy/migration_lint.py: a
# drop, rename or retype the serving release still depends on) is built and
# then HELD, not switched to: rolling back past it needs a database restore,
# so a person decides when it ships. The state file records `<sha> held`, the
# timer leaves it alone, and `deploy.sh --approve-destructive <sha>` (or
# `deploy.sh <sha> --approve-destructive <sha>`) ships it. The approval names
# the commit: if `production` has moved on since, the newer commit's migrations
# are checked, not waved through. docs/DEPLOY.md, "Writing
# migrations that roll back".
#
# Runs as root from ghsci-deploy.service. `production` is moved only by ci.yml's
# promote job, only after every check passed on that commit, and only forward.
# No identity on this box is reachable from GitHub: the only credential is a
# read-only deploy key on root's own mirror. Builds run as the service user
# (runuser), never as root.
#
# Thin on purpose: `release.sh` builds and verifies a candidate without touching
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
set -euo pipefail

APP_DIR="${GHSCI_APP_DIR:-/opt/ghsci}"
KEEP="${GHSCI_KEEP_RELEASES:-3}"
ASSET_STORE="${GHSCI_ASSET_STORE:-$APP_DIR/assets}"
ASSET_KEEP_DAYS="${GHSCI_ASSET_KEEP_DAYS:-14}"

pull_deploy() {
  local pull_root="${GHSCI_PULL_ROOT:-/var/lib/ghsci-deploy}"
  local repo="$pull_root/source.git" state="$pull_root/state"
  local branch="${GHSCI_DEPLOY_BRANCH:-production}" main="${GHSCI_MAIN_BRANCH:-main}"
  local service_user="${GHSCI_SERVICE_USER:-ghsci}"
  local marker="${GHSCI_ADMISSION_MARKER:-$APP_DIR/.apply-blocked}"
  local dry_run=0 manual="" drain="${GHSCI_DRAIN_TIMEOUT_S:-900}" approve=0 approved=""

  while [ $# -gt 0 ]; do
    case "$1" in
      --dry-run) dry_run=1 ;;
      --approve-destructive) approved="${2:?--approve-destructive needs the held commit}"; shift ;;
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

  # Check under the lock, before even repairing an interrupted switch.
  if [ -e "$APP_DIR/.recovery-required" ]; then
    echo "FAIL: $APP_DIR/.recovery-required exists. See docs/DEPLOY.md, Restoring the database." >&2
    return 1
  fi

  # Bounded: a hung fetch would hold the lock, and every deploy, for the unit's 2 h.
  timeout 120 git -C "$repo" fetch --quiet --prune origin \
    "+refs/heads/$main:refs/remotes/origin/$main" || { echo "FAIL: cannot fetch $main" >&2; return 1; }
  if ! timeout 120 git -C "$repo" fetch --quiet origin "+refs/heads/$branch:refs/remotes/origin/$branch" 2>/dev/null; then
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
    live="$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["commit"])' \
      "$APP_DIR/current/release-manifest.json" 2>/dev/null || true)"
  fi
  if [ -n "$approved" ]; then
    approved="$(git -C "$repo" rev-parse --verify --quiet "$approved^{commit}")" \
      || { echo "FAIL: the approved commit is not in the mirror" >&2; return 1; }
    if [ "$approved" != "$target" ]; then
      echo "FAIL: you approved $approved, but the target is $target; its migrations were not reviewed. Check them with: deploy.sh --dry-run" >&2
      return 1
    fi
    approve=1
  fi
  local recorded_sha="" recorded_phase="" retry_at=""
  if [ -f "$state" ]; then read -r recorded_sha recorded_phase retry_at < "$state" || true; fi

  # The decision, in order. Every refusal says what to do instead.
  local decision="deploy"
  if ! git -C "$repo" merge-base --is-ancestor "$target" "origin/$main"; then
    echo "FAIL: $target is not on $main — only commits on $main are deployed" >&2
    return 1
  elif [ "$target" != "$live" ] && ! verify_signature "$repo" "$target"; then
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
      held) [ "$approve" = 1 ] || decision="held" ;;
      deferred) [ "$(date +%s)" -ge "${retry_at:-0}" ] || decision="deferred" ;;
    esac
  fi
  echo "==> live ${live:-none}, target $target ($( [ -n "$manual" ] && echo manual || echo "origin/$branch")): $decision"
  [ "$dry_run" = 1 ] && return 0

  # switch.sh keeps this file for as long as it holds the marker up and the
  # watchdog stopped. Holding the lock proves no switch is running, so finding it
  # means one was killed: repair what it left. Without it, a marker or a stopped
  # watchdog is an operator's own maintenance and is left alone.
  if [ -e "$APP_DIR/.switch-in-progress" ]; then
    echo "==> a switch was killed; clearing its admission marker and restarting the watchdog"
    rm -f "$marker"
    systemctl enable --now ghsci-watchdog.timer 2>/dev/null || echo "  !! could not enable ghsci-watchdog.timer" >&2
    rm -f "$APP_DIR/.switch-in-progress"
  fi

  case "$decision" in
    live) printf '%s done\n' "$target" > "$state"; echo "==> already live"; return 0 ;;
    behind) echo "==> live is ahead of $branch (a manual deploy); nothing to do"; return 0 ;;
    diverged)
      echo "FAIL: live $live and $branch $target have diverged; deploy one by hand: deploy.sh <sha>" >&2
      return 1 ;;
    attempted) echo "==> $target was already $recorded_phase; waiting for a newer commit"; return 0 ;;
    deferred) echo "==> $target is waiting for running work to finish; next try at $(date -u -d "@$retry_at" 2>/dev/null || echo "$retry_at")"; return 0 ;;
    held)
      echo "==> $target is HELD: it brings a destructive migration. Ship it with: deploy.sh --approve-destructive $target"
      return 0 ;;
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
  # release.sh runs from here as the service user, so the service group may pass
  # through the pull root (0710: traverse, not list) and read the work dir, and
  # no one else may either. Neither is writable by the service user, so what
  # root runs from here later is still what root extracted. Set on every run:
  # a pull root created 0700 failed every build with "Permission denied".
  chgrp "$service_user" "$pull_root" "$work"
  chmod 0710 "$pull_root"
  chmod 0750 "$work"
  # The candidate's own deploy scripts, extracted by root from the commit itself:
  # root runs nothing a less privileged user could have edited.
  mkdir "$work/builder"
  git -C "$repo" archive "$target" deploy | tar -x -C "$work/builder"

  # A release already built from this commit (a rollback, or a retry after a
  # failed switch) is switched to as is.
  for manifest in "$APP_DIR"/releases/*-"${target:0:8}"/release-manifest.json; do
    [ -f "$manifest" ] || continue
    if [ "$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("commit",""))' "$manifest")" = "$target" ]; then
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
    # A home of the build's own (npm, pip and uv config and caches): the API runs
    # as the same user and can write that user's real home, where an .npmrc or a
    # forged cache entry would run code in the build root then trusts. The API's
    # unit hides all of $pull_root.
    install -d -m 0700 "$pull_root/build-home"
    chown "$service_user:$service_user" "$pull_root/build-home"
    # `nice`: people using the site come before the build. Not the switch, whose
    # length is the downtime.
    # A session of its own, no stdin and no lock: as `as_service` in switch.sh.
    if ! nice -n 10 setsid -w runuser -u "$service_user" -- env HOME="$pull_root/build-home" \
      GHSCI_SOURCE_TARBALL="$work/source.tar" GHSCI_DEPLOY_LOCK_HELD=1 GHSCI_APP_DIR="$APP_DIR" \
      "$work/builder/deploy/release.sh" "$target" "$id" </dev/null 9>&-; then
      printf '%s failed\n' "$target" > "$state"
      echo "FAIL: building $target failed; production is unchanged" >&2
      return 1
    fi
  else
    echo "==> Reusing release $id, already built from $target"
  fi
  # The service user built the release and the API runs as that user, so left as
  # built, code execution in the API could edit the code it runs next. The group
  # keeps read and execute. Every release, since a rollback switches to an older
  # one; `releases/` itself stays the service user's, for the next build. So root
  # still runs nothing from a release (switch.sh), and follows no link a build may
  # have planted here: `-h`, and no trailing slash.
  local release
  for release in "$APP_DIR"/releases/*/; do
    chown -hR "root:$service_user" "${release%/}"
  done

  # The candidate's own linter, extracted by root with the rest of its deploy
  # scripts, reads the manifest release.sh wrote and the serving release's. A
  # commit that predates the linter cannot declare anything, so it is not held.
  local lint="$work/builder/deploy/migration_lint.py" verdict="" lint_rc=0 live_dir
  if [ "$approve" != 1 ] && [ -f "$lint" ]; then
    live_dir="$(readlink -f "$APP_DIR/current" 2>/dev/null || true)"
    verdict="$(python3 "$lint" compare --candidate "$APP_DIR/releases/$id" \
      --live "$live_dir" --fail-on-destructive)" || lint_rc=$?
    if [ "$lint_rc" -ne 0 ]; then
      local why
      if [ "$lint_rc" -eq 3 ]; then
        # The host python3 (3.10 on hpc4ai): no 3.12-only f-string quoting.
        why="$(printf '%s' "$verdict" | python3 -I -c '
import json, sys
v = json.load(sys.stdin)
items = sorted(v["new_destructive"].items())
print("; ".join("%s (%s)" % (m, ", ".join(r)) for m, r in items) or v["reason"])')"
      else
        why="its migrations could not be checked (migration_lint.py exited $lint_rc)"
      fi
      printf '%s held\n' "$target" > "$state"
      local msg="HOLD: $target ($id) is built but NOT deployed: $why. Rolling back past a destructive migration needs a database restore. Ship it with: deploy.sh ${manual:+$manual }--approve-destructive $target (docs/DEPLOY.md, 'Writing migrations that roll back')"
      echo "==> $msg" >&2
      logger -t ghsci-deploy -p daemon.warning "$msg" 2>/dev/null || true
      # A hold is a decision, not a failure: the timer reports success. A person
      # who asked for this commit by hand is told it did not ship.
      [ -z "$manual" ] || return 1
      return 0
    fi
  fi

  echo "==> Switching to $id"
  local switch_rc=0
  GHSCI_SWITCH_COMMIT="$target" GHSCI_DRAIN_TIMEOUT_S="$drain" "$work/builder/deploy/switch.sh" "$id" || switch_rc=$?
  if [ "$switch_rc" -eq 75 ]; then
    # Work was still running when the drain gave up; nothing was stopped and the
    # release is fine, so the timer tries again. ops-status.yml goes red meanwhile.
    printf '%s deferred %s\n' "$target" "$(($(date +%s) + 1800))" > "$state"
    echo "FAIL: $id not switched to: running work did not finish within ${drain}s. The timer, when enabled, retries in 30 minutes" >&2
    return 1
  elif [ "$switch_rc" -ne 0 ]; then
    printf '%s failed\n' "$target" > "$state"
    echo "FAIL: switching to $id failed (see switch.sh recovery instructions above)" >&2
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
  # Only plain ids: the service user can create any name here, one with a newline
  # reads as an empty line, and `rm -rf releases/` would remove every release.
  ls -1 "$APP_DIR/releases" 2>/dev/null | { grep -xE '[A-Za-z0-9][A-Za-z0-9._-]*' || true; } | sort -r | tail -n "+$((KEEP + 1))" | while read -r old; do
    [ "$old" = "$live" ] && continue
    [ "$old" = "$prev" ] && continue
    echo "    removing $old"
    rm -rf "${APP_DIR:?}/releases/$old"
  done
}

# Mark-and-sweep of the shared asset store, as the user that owns it.
collect_assets() {
  local id="$1" as_user="$2"
  [ -d "$ASSET_STORE" ] || return 0
  echo "==> Collecting unreferenced frontend assets (grace: ${ASSET_KEEP_DAYS}d)"
  setsid -w runuser -u "$as_user" -- "$APP_DIR/releases/$id/venv/bin/python" -m ghsci.tools.frontend_assets gc \
    "$ASSET_STORE" --releases "$APP_DIR/releases" --keep-days "$ASSET_KEEP_DAYS" --apply \
    </dev/null 9>&-
}

# Only a signed commit ships (plan SEC-2). Every commit on main is a pull request
# merged on GitHub, which signs it with its web-flow key; a push straight to main
# or production, or one made with CI's token, carries no such signature, so
# neither can put code on this box by itself. Trusted keys live in root-only
# $GHSCI_DEPLOY_TRUST_DIR: gnupg/ (GitHub's key, and any maintainer's) and
# allowed_signers (maintainers' SSH keys). A box that holds neither refuses to
# deploy (docs/DEPLOY.md, "Signed deploys"): a missing store must not mean
# "verify nothing". GHSCI_DEPLOY_ALLOW_UNSIGNED=1 ships one anyway, loudly: for
# a box not provisioned yet, and for the day GitHub rotates its key first.
verify_signature() {
  local repo="$1" target="$2" out
  local trust="${GHSCI_DEPLOY_TRUST_DIR:-/etc/ghsci-deploy/trusted-signers}"
  if [ ! -d "$trust/gnupg" ] && [ ! -f "$trust/allowed_signers" ]; then
    if [ "${GHSCI_DEPLOY_ALLOW_UNSIGNED:-}" = 1 ]; then
      local none="commit signatures are NOT verified: no trusted keys in $trust; deploying anyway (GHSCI_DEPLOY_ALLOW_UNSIGNED=1)"
      echo "  !! $none" >&2
      logger -t ghsci-deploy -p daemon.warning "$none" 2>/dev/null || true
      return 0
    fi
    echo "FAIL: no trusted keys in $trust, so no commit can be verified and nothing is deployed. Provision them as docs/DEPLOY.md, 'Signed deploys', says." >&2
    return 1
  fi
  if out="$(GNUPGHOME="$trust/gnupg" git -C "$repo" \
    -c "gpg.ssh.allowedSignersFile=$trust/allowed_signers" verify-commit "$target" 2>&1)"; then
    echo "==> $target is signed by a trusted key"
    return 0
  fi
  if [ "${GHSCI_DEPLOY_ALLOW_UNSIGNED:-}" = 1 ]; then
    local msg="$target is NOT signed by a trusted key; deploying anyway (GHSCI_DEPLOY_ALLOW_UNSIGNED=1)"
    echo "  !! $msg" >&2
    logger -t ghsci-deploy -p daemon.warning "$msg" 2>/dev/null || true
    return 0
  fi
  echo "FAIL: $target is not signed by a trusted key, so it is not deployed. Commits merged on GitHub are; a push straight to main or production is not. git verify-commit said:" >&2
  printf '%s\n' "$out" | sed 's/^/    /' >&2
  return 1
}

pull_deploy "$@"
