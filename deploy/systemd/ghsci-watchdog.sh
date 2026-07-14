#!/usr/bin/env bash
# GHSCI API liveness watchdog — restart ghsci-api only if its event LOOP wedges.
#
# ghsci-api runs a SINGLE uvicorn worker (one event loop). If a sync/blocking call
# ever runs on that loop, EVERY request hangs while the process stays alive — so
# systemd's `Restart=on-failure` (crash-only) never fires.
#
# Two independent probes per tick:
#
#   1. LIVENESS → /api/v1/health (restart signal). Dependency-free: no DB, no shared
#      threadpool. It answers whenever the loop can schedule it, so a timeout means the
#      loop itself is wedged → restart. It does NOT touch the DB gate, so it never 503s
#      under DB contention (unlike the old /api/v1/projects probe, which — now that the
#      DB gate returns 503 when saturated — would restart a HEALTHY API mid-analysis).
#
#   2. READINESS → /api/v1/ready (log-only, NEVER restarts). Runs one bounded DB probe
#      through the gate. Persistent failure = the DB is not serving (deadlock/overload).
#      Until an independent run-progress signal exists (Part B), a readiness failure
#      cannot be distinguished from a legitimately busy DB, so recovery stays MANUAL:
#      this only records the condition to journald (`logger -t ghsci-readiness`).
#
# WARNING: the restart is a BACKSTOP, not a fix. Restarting mid-apply can drop in-flight
# work (DuckDB is single-writer; applies run in child processes). The real fix keeps
# blocking work off the async loop (the DB execution gate). See docs/DEPLOY.md.
set -uo pipefail

BASE="${GHSCI_WATCHDOG_BASE:-http://127.0.0.1:8000}"
HEALTH_URL="${GHSCI_WATCHDOG_URL:-${BASE}/api/v1/health}"
READY_URL="${GHSCI_READY_URL:-${BASE}/api/v1/ready}"
TIMEOUT="${GHSCI_WATCHDOG_TIMEOUT:-8}"   # seconds per probe
RETRIES="${GHSCI_WATCHDOG_RETRIES:-3}"   # consecutive failures before acting (anti-flap)
GAP="${GHSCI_WATCHDOG_GAP:-3}"           # seconds between retries

# --- 1) Liveness: a wedged loop can't answer /health → restart. ---
health_ok=""
for i in $(seq 1 "$RETRIES"); do
	if curl -fsS -m "$TIMEOUT" "$HEALTH_URL" >/dev/null 2>&1; then
		health_ok=1
		break
	fi
	[ "$i" -lt "$RETRIES" ] && sleep "$GAP"
done

if [ -z "$health_ok" ]; then
	logger -t ghsci-watchdog "API liveness unresponsive on ${HEALTH_URL} (${RETRIES}x >${TIMEOUT}s) — restarting ghsci-api"
	systemctl restart ghsci-api
	exit 0
fi

# --- 2) Readiness: log-only. The loop is alive; is the DB serving? ---
# NOTE: does NOT restart. A busy DB (long apply) and a deadlocked DB both fail this;
# they are not yet distinguishable, so recovery is manual (Part B refines this).
for i in $(seq 1 "$RETRIES"); do
	if curl -fsS -m "$TIMEOUT" "$READY_URL" >/dev/null 2>&1; then
		exit 0
	fi
	[ "$i" -lt "$RETRIES" ] && sleep "$GAP"
done

logger -t ghsci-readiness "API not ready on ${READY_URL} (${RETRIES}x >${TIMEOUT}s) — DB not serving; NOT restarting (manual recovery, see docs/DEPLOY.md)"
exit 0
