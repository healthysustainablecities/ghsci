#!/usr/bin/env bash
# GHSCI — reset the data layer to first-run state.
#
# Recovers a corrupted global DuckDB (journal shows: "database has been
# invalidated because of a previous fatal error ... must be restarted") and/or
# wipes to a clean slate. A restart alone does NOT fix on-disk corruption — the
# file must be replaced, which is what this does: stop the services, delete the
# DuckDB files + derived caches/uploads, restart. On startup the API recreates a
# fresh global.duckdb (+ migrations) and re-seeds the built-in example
# (GHSCI_EXECUTOR__SEED_BUILTIN_EXAMPLES) -> the "first run" state.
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

# DATA_DIR is the single storage knob (deploy/.env.production.example); read it
# from the host .env so this never drifts from the real path. Default to the
# documented location.
DATA_DIR="$(grep -E '^GHSCI_STORAGE__DATA_DIR=' "$APP_DIR/.env" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '[:space:]')"
DATA_DIR="${DATA_DIR:-$APP_DIR/data}"

# Sanity guard — never wipe a root/app/empty path even if .env is malformed.
case "$DATA_DIR" in
"" | / | /opt/ghsci | /opt/ghsci/)
	echo "refusing to wipe unsafe DATA_DIR='$DATA_DIR'" >&2
	exit 1
	;;
esac
[ -d "$DATA_DIR" ] || {
	echo "DATA_DIR '$DATA_DIR' not found" >&2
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

echo "==> wiping data"
# Explicit paths (not a glob) so a surprise entry under DATA_DIR is never nuked.
# Deleting contents leaves DATA_DIR itself (and its ghsci ownership) intact; the
# service recreates the subdirs it needs on startup.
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
