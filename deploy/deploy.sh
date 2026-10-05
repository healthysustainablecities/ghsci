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

# Host-level, so it lives here rather than in the release: .env is deliberately
# outside every release directory and survives them all. Add-if-missing, so an
# operator who set it False is still honoured.
if ! grep -q '^GHSCI_EXECUTOR__SEED_BUILTIN_EXAMPLES=' "$APP_DIR/.env" 2>/dev/null; then
  echo "==> Enabling built-in example seeding in .env"
  echo 'GHSCI_EXECUTOR__SEED_BUILTIN_EXAMPLES=true' >> "$APP_DIR/.env"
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

# Keep a few releases so `switch.sh --rollback` has somewhere to go. Never prune
# what is live or what rollback points at.
echo "==> Pruning old releases (keeping $KEEP)"
PREV="$(cat "$APP_DIR/.previous-release" 2>/dev/null || true)"
LIVE="$(basename "$(readlink -f "$APP_DIR/current")")"
# Release ids are timestamp-prefixed, so `ls` sorts them correctly and the
# SC2012 "use find instead" advice buys nothing here.
# NOTE: the explanation goes on its own line. shellcheck parses everything after
# `disable=` as more codes, so trailing prose is SC1125 ("invalid key=value
# pair") and the directive is silently dropped along with it.
# shellcheck disable=SC2012
ls -1 "$APP_DIR/releases" | sort -r | tail -n "+$((KEEP + 1))" | while read -r old; do
  [ "$old" = "$LIVE" ] && continue
  [ "$old" = "$PREV" ] && continue
  echo "    removing $old"
  chmod -R u+w "$APP_DIR/releases/$old" 2>/dev/null || true
  rm -rf "${APP_DIR:?}/releases/$old"
done

# Assets outlive the release that introduced them, on purpose: a tab holding the
# previous index.html still lazy-loads chunks by their old hashed names for as
# long as it stays open. So collection runs AFTER pruning, under the same lock,
# and marks from whatever releases pruning just left behind.
#
# Mark-and-sweep, never mtime: a chunk carried unchanged into a new build keeps
# its original mtime, so an age-only sweep would delete a file the live release
# still references.
if [ -d "$ASSET_STORE" ]; then
  echo "==> Collecting unreferenced frontend assets (grace: ${ASSET_KEEP_DAYS}d)"
  "$APP_DIR/releases/$ID/venv/bin/python" -m ghsci.tools.frontend_assets gc \
    "$ASSET_STORE" --releases "$APP_DIR/releases" \
    --keep-days "$ASSET_KEEP_DAYS" --apply
fi

echo "==> Deployed $ID ($COMMIT)"
