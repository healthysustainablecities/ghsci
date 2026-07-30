#!/usr/bin/env bash
# GHSCI deploy — build an immutable release from origin/main, then switch to it.
#
# Run by the self-hosted runner after CI passes on main, and safe to re-run by
# hand. Thin on purpose: `release.sh` builds and verifies a candidate without
# touching production, `switch.sh` drains and flips. What each guarantees is
# documented there rather than restated here.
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
HERE="$(cd "$(dirname "$0")" && pwd)"

echo "==> Fetching $REF"
git -C "$SRC_REPO" fetch --prune origin
COMMIT="$(git -C "$SRC_REPO" rev-parse "$REF")"

# Already live? Re-running a deploy must not churn production for nothing — the
# runner retries, and workflow_dispatch exists.
CURRENT="$(readlink -f "$APP_DIR/current" 2>/dev/null || true)"
if [ -n "$CURRENT" ] && [ -f "$CURRENT/release-manifest.json" ]; then
  ACTIVE="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["commit"])' \
    "$CURRENT/release-manifest.json" 2>/dev/null || true)"
  if [ "$ACTIVE" = "$COMMIT" ]; then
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

echo "==> Building release $ID from $COMMIT"
"$HERE/release.sh" "$COMMIT" "$ID"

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
# shellcheck disable=SC2012 — release ids are timestamp-prefixed, so `ls` sorts them
ls -1 "$APP_DIR/releases" | sort -r | tail -n "+$((KEEP + 1))" | while read -r old; do
  [ "$old" = "$LIVE" ] && continue
  [ "$old" = "$PREV" ] && continue
  echo "    removing $old"
  chmod -R u+w "$APP_DIR/releases/$old" 2>/dev/null || true
  rm -rf "${APP_DIR:?}/releases/$old"
done

echo "==> Deployed $ID ($COMMIT)"
