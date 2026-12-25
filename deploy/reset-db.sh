#!/usr/bin/env bash
# GHSCI — reset the data layer of a DuckDB (community) install to first-run state.
# On PostgreSQL it refuses: use the factory reset, POST /api/v1/system/reset.
#
# Recovers a corrupted global DuckDB (journal shows: "database has been
# invalidated because of a previous fatal error ... must be restarted") and/or
# wipes to a clean slate. A restart alone does NOT fix on-disk corruption — the
# file must be replaced, which is what this does: stop the services, delete the
# DuckDB files + derived caches/uploads, restart. On startup the API recreates a
# fresh global.duckdb (+ migrations) and re-seeds the built-in example fixture
# (every boot, no setting gates it) -> the "first run" state.
#
# IRREVERSIBLE: all projects, runs, uploads, and cached downloads are destroyed.
# Keeps: the host .env, the code, and logs.
#
# Usage (on the server):  sudo /opt/ghsci/deploy/reset-db.sh [--yes]
#   --yes / -y   skip the type-to-confirm prompt (for automation)
set -euo pipefail

[ "$(id -u)" -eq 0 ] || {
	echo "run as root: sudo $0 ${*:-}" >&2
	exit 1
}

APP_DIR="${GHSCI_APP_DIR:-/opt/ghsci}"

# A reset and a release switch both stop the API and mutate /opt/ghsci, so the
# reset takes the deploy's own lock: neither can interleave with the other, and
# ghsci-deploy.timer just tries again next minute.
exec 9>"$APP_DIR/.deploy.lock"
flock -n 9 || {
	echo "a deploy holds $APP_DIR/.deploy.lock; run this again when it has finished" >&2
	exit 1
}

# DATA_DIR is the single storage knob (deploy/.env.production.example); read it
# from the host .env so this never drifts from the real path. Default to the
# documented location.
DATA_DIR="$(grep -E '^GHSCI_STORAGE__DATA_DIR=' "$APP_DIR/.env" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '[:space:]')"
DATA_DIR="${DATA_DIR:-$APP_DIR/data}"

# The server edition keeps every project's data in PostgreSQL, which nothing
# below touches. Deleting global.sqlite here would leave those rows with no
# project to delete them by, and the API would re-seed beside them.
if grep -qE '^GHSCI_(EDITION=["'\'']?server|STORAGE__BACKEND=postgres|STORAGE__DSN=.)' "$APP_DIR/.env" 2>/dev/null; then
	echo "refusing: $APP_DIR/.env selects PostgreSQL. This script deletes files only;" >&2
	echo "use the factory reset (POST /api/v1/system/reset), which also empties the database." >&2
	exit 1
fi

# Sanity guard — never wipe a root/app/empty path even if .env is malformed.
#
# /mnt/work matters as much as / does now. Storage moved onto the shared vdb
# volume, and that volume's top level is other people's: it holds a `projects/`
# and a `scratch/` belonging to different users, which are two of the exact names
# the rm below deletes. A DATA_DIR of "/mnt/work" would therefore destroy
# unrelated research data, not just this app's.
case "$DATA_DIR" in
"" | / | /opt/ghsci | /opt/ghsci/ | /mnt | /mnt/ | /mnt/work | /mnt/work/)
	echo "refusing to wipe unsafe DATA_DIR='$DATA_DIR'" >&2
	exit 1
	;;
esac
[ -d "$DATA_DIR" ] || {
	echo "DATA_DIR '$DATA_DIR' not found" >&2
	exit 1
}
# A mount point is never the data dir — it is the volume the data dir sits on.
# This catches any future shared volume without needing to be told its name.
#
# FAILS CLOSED. An unreadable path makes findmnt print nothing, and comparing ""
# against the data dir is false — which would have waved the delete through on
# exactly the paths too locked-down to inspect. No answer is not a yes.
MOUNT_POINT="$(findmnt -no TARGET -T "$DATA_DIR" 2>/dev/null || true)"
[ -n "$MOUNT_POINT" ] || {
	echo "refusing to wipe DATA_DIR='$DATA_DIR': cannot determine which volume it is on" >&2
	exit 1
}
if [ "$MOUNT_POINT" = "${DATA_DIR%/}" ]; then
	echo "refusing to wipe DATA_DIR='$DATA_DIR': it is a mount point, not a data directory" >&2
	exit 1
fi
# Owned by the service account, or it is not ours to delete. On a shared volume
# this is the check that distinguishes our directory from someone else's.
OWNER="$(stat -c %U "$DATA_DIR" 2>/dev/null || echo '?')"
[ "$OWNER" = "ghsci" ] || {
	echo "refusing to wipe DATA_DIR='$DATA_DIR': owned by '$OWNER', expected 'ghsci'" >&2
	exit 1
}

echo "RESET GHSCI data under: $DATA_DIR"
echo "  deletes: global.duckdb(+.wal), global.sqlite(+-wal,-shm), projects/, cache/, uploads/, scratch/"
echo "  keeps:   $APP_DIR/.env, code, logs        (IRREVERSIBLE)"
if [ "${1:-}" != "--yes" ] && [ "${1:-}" != "-y" ]; then
	read -r -p 'Type RESET to proceed: ' ans
	[ "$ans" = "RESET" ] || {
		echo "aborted"
		exit 1
	}
fi

echo "==> stopping services"
systemctl stop ghsci-api
API_STOPPED=1

# Once the stop succeeds, every error path must make a best effort to restore
# service. Without this trap, a permission or filesystem failure during the wipe
# would turn a failed maintenance action into an avoidable outage.
restart_after_failure() {
	status=$?
	trap - EXIT
	if [ "$API_STOPPED" -eq 1 ]; then
		echo "==> reset failed; attempting to restart ghsci-api" >&2
		systemctl start ghsci-api || true
	fi
	exit "$status"
}
trap restart_after_failure EXIT

echo "==> wiping data"
# Explicit paths (not a glob) so a surprise entry under DATA_DIR is never nuked.
# Deleting contents leaves DATA_DIR itself (and its ghsci ownership) intact; the
# service recreates the subdirs it needs on startup.
# NEVER add data/auth.sqlite (the identity store, 21_MULTI_USER.md §5.2) or the
# activation sentinel to the rm below. Identity must survive every reset by
# construction — a data reset wipes projects and the control plane, but every
# user must still log in with the same credentials afterwards. The regression
# net is tests/integration/test_reset_preserves_identity.py.
#
# global.sqlite is the SQLite control plane (ADR 0003) — a second physical
# database holding its own _migration ledger. Leaving it while replacing
# global.duckdb is not a clean slate: a release that rewrote an already-applied
# control_sqlite baseline hits MigrationChecksumMismatch on startup and the API
# refuses to boot. WAL mode leaves -wal/-shm sidecars belonging to the same
# generation, so they go with it.
rm -rf \
	"$DATA_DIR/global.duckdb" "$DATA_DIR/global.duckdb.wal" \
	"$DATA_DIR/global.sqlite" "$DATA_DIR/global.sqlite-wal" \
	"$DATA_DIR/global.sqlite-shm" \
	"$DATA_DIR/projects" "$DATA_DIR/cache" "$DATA_DIR/uploads" "$DATA_DIR/scratch"

echo "==> starting services (API rebuilds the DB + re-seeds the example)"
# The API serves the SPA too, so this is the whole web tier on a migrated box.
systemctl start ghsci-api
API_STOPPED=0
trap - EXIT

echo "==> waiting for API health"
for _ in $(seq 1 30); do
	if curl -fsS -m 5 http://127.0.0.1:8000/api/v1/health >/dev/null 2>&1; then
		echo "OK — reset complete, API healthy."
		exit 0
	fi
	sleep 2
done
echo "WARN: API not healthy after 60s — check: journalctl -u ghsci-api -n 50" >&2
exit 1
