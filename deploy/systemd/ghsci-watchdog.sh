#!/usr/bin/env bash
# GHSCI API liveness watchdog — restart ghsci-api if its event loop wedges.
#
# ghsci-api runs a SINGLE uvicorn worker (one event loop). If a sync/blocking call
# ever runs on that loop, EVERY request hangs while the process stays alive — so
# systemd's `Restart=on-failure` (crash-only) never fires. This probe hits a CHEAP
# real API route that goes THROUGH the event loop, so a wedged loop makes it hang;
# on repeated timeout it restarts the service.
#
# It deliberately targets a cheap read route: if THAT hangs, the loop is genuinely
# wedged (a big compute alone, which runs in child apply-workers, would not block it).
#
# WARNING: this is a BACKSTOP, not a fix. Restarting mid-apply can drop in-flight
# work (DuckDB is single-writer; applies run in child processes). The real fix is to
# keep blocking work off the async loop — see deploy/README / the journal logs.
set -uo pipefail

# Probe a DB-backed route (lists projects): the 2026-07-13 hang showed cached routes
# like /api/v1/catalog/enums kept returning 200 while DB-backed ones hung under compute
# contention — so probe the path that actually wedges, not a static one.
URL="${GHSCI_WATCHDOG_URL:-http://127.0.0.1:8000/api/v1/projects}"
TIMEOUT="${GHSCI_WATCHDOG_TIMEOUT:-8}"   # seconds per probe
RETRIES="${GHSCI_WATCHDOG_RETRIES:-3}"   # consecutive failures before restart (anti-flap)
GAP="${GHSCI_WATCHDOG_GAP:-3}"           # seconds between retries

for i in $(seq 1 "$RETRIES"); do
	if curl -fsS -m "$TIMEOUT" "$URL" >/dev/null 2>&1; then
		exit 0 # healthy
	fi
	[ "$i" -lt "$RETRIES" ] && sleep "$GAP"
done

logger -t ghsci-watchdog "API unresponsive on ${URL} (${RETRIES}x >${TIMEOUT}s) — restarting ghsci-api"
systemctl restart ghsci-api
