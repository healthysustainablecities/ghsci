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
# Then the OPERATIONAL CONDITIONS (section 3), which never restart anything
# either: are the backups as fresh as the recovery point objective says they
# must be? Each condition is `warn` or `page`, logged to journald under
# `ghsci-ops` — a warning at most once an hour, a page at most every five
# minutes — so a condition that persists stays visible without flooding.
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

# Operational conditions. 0 turns section 3 off (the branch tests do).
OPS_CHECKS="${GHSCI_WATCHDOG_OPS_CHECKS:-1}"
# Rate-limit state. A tmpfs is right: after a reboot every condition is news.
STATE_DIR="${GHSCI_WATCHDOG_STATE_DIR:-/run/ghsci-watchdog}"
WARN_EVERY_S="${GHSCI_WATCHDOG_WARN_EVERY_S:-3600}"
PAGE_EVERY_S="${GHSCI_WATCHDOG_PAGE_EVERY_S:-300}"
BACKUP_ENV="${GHSCI_BACKUP_ENV:-/etc/ghsci-backup/backup.env}"
BACKUP_STATE="${GHSCI_BACKUP_STATE_DIR:-/var/lib/ghsci-backup}"
LITESTREAM_CONF="${GHSCI_LITESTREAM_CONF:-/etc/ghsci-backup/litestream.yml}"
IDENTITY_ARCHIVE="${GHSCI_BACKUP_DIR:-/opt/ghsci/backups/auth}"

# Backup freshness, in seconds: <warn> <page>. The same numbers as
# deploy/backup_config.py THRESHOLDS (a test holds them equal) and as
# docs/architecture/22_PRODUCTION_READINESS.md §8.
RECOVERY_POINT_AGE="3600 7200"      # newest verified WAL archive: the RPO is 1 h
BASE_BACKUP_AGE="93600 180000"      # newest full/diff/incr: a nightly missed, two
IDENTITY_ARCHIVE_AGE="7200 14400"   # newest local identity snapshot (hourly)
RESTORE_DRILL_AGE="2592000 3888000" # last restore drill: 30 and 45 days

# --- 1) Liveness: a wedged loop can't answer /health → restart. ---
health_ok=""
for i in $(seq 1 "$RETRIES"); do
	if curl -fsS -m "$TIMEOUT" "$HEALTH_URL" >/dev/null 2>&1; then
		health_ok=1
		break
	fi
	[ "$i" -lt "$RETRIES" ] && sleep "$GAP"
done

ready_ok=""
if [ -z "$health_ok" ]; then
	logger -t ghsci-watchdog "API liveness unresponsive on ${HEALTH_URL} (${RETRIES}x >${TIMEOUT}s) — restarting ghsci-api"
	systemctl restart ghsci-api
else
	# --- 2) Readiness: log-only. The loop is alive; is the DB serving? ---
	# NOTE: does NOT restart. A busy DB (long apply) and a deadlocked DB both fail this;
	# they are not yet distinguishable, so recovery is manual (Part B refines this).
	for i in $(seq 1 "$RETRIES"); do
		if curl -fsS -m "$TIMEOUT" "$READY_URL" >/dev/null 2>&1; then
			ready_ok=1
			break
		fi
		[ "$i" -lt "$RETRIES" ] && sleep "$GAP"
	done
	if [ -z "$ready_ok" ]; then
		logger -t ghsci-readiness "API not ready on ${READY_URL} (${RETRIES}x >${TIMEOUT}s) — DB not serving; NOT restarting (manual recovery, see docs/DEPLOY.md)"
	fi
fi

[ "$OPS_CHECKS" = "0" ] && exit 0

# --- 3) Operational conditions: log, never restart. ---
mkdir -p "$STATE_DIR" 2>/dev/null || true
OPS_PAGE=()
OPS_WARN=()
NOW="$(date +%s)"

# ops <warn|page> <key> <message>: record the condition; log it unless the same
# key at the same level was logged within its interval.
ops() {
	local level="$1" key="$2" msg="$3" every prio stamp last
	if [ "$level" = page ]; then
		OPS_PAGE+=("$msg")
		every="$PAGE_EVERY_S"
		prio=daemon.err
	else
		OPS_WARN+=("$msg")
		every="$WARN_EVERY_S"
		prio=daemon.warning
	fi
	stamp="$STATE_DIR/ops-$key.$level"
	last="$(cat "$stamp" 2>/dev/null || echo 0)"
	case "$last" in '' | *[!0-9]*) last=0 ;; esac
	if [ $((NOW - last)) -ge "$every" ]; then
		logger -t ghsci-ops -p "$prio" "$(printf '%s' "$level" | tr '[:lower:]' '[:upper:]'): $msg"
		echo "$NOW" >"$stamp" 2>/dev/null || true
	fi
}

human() {
	local s="$1"
	if [ "$s" -ge 86400 ]; then
		echo "$((s / 86400))d$(((s % 86400) / 3600))h"
	elif [ "$s" -ge 3600 ]; then
		echo "$((s / 3600))h$(((s % 3600) / 60))m"
	else
		echo "$((s / 60))m"
	fi
}

# age_of <file>...: seconds since the newest of the files that exist; empty if none.
age_of() {
	local newest=0 f m
	for f in "$@"; do
		[ -e "$f" ] || continue
		m="$(stat -c %Y "$f" 2>/dev/null || echo 0)"
		[ "$m" -gt "$newest" ] && newest="$m"
	done
	[ "$newest" -gt 0 ] && echo $((NOW - newest))
}

# check_age <key> <what> <age> "<warn> <page>" [level when there is none yet]
check_age() {
	local key="$1" what="$2" age="$3" warn page
	read -r warn page <<<"$4"
	if [ -z "$age" ]; then
		ops "${5:-page}" "$key" "$what: there is none yet"
	elif [ "$age" -gt "$page" ]; then
		ops page "$key" "$what is $(human "$age") old (pages after $(human "$page"))"
	elif [ "$age" -gt "$warn" ]; then
		ops warn "$key" "$what is $(human "$age") old (warns after $(human "$warn"))"
	fi
}

check_backups() {
	if [ ! -f "$BACKUP_ENV" ]; then
		ops warn backups-unconfigured "off-host backups are NOT configured ($BACKUP_ENV is missing): the Postgres project data has no copy off this box. docs/DEPLOY.md, 'Off-host backups'"
	else
		check_age recovery-point "the newest WAL archive proven off the box (the recovery point)" \
			"$(age_of "$BACKUP_STATE/pg/archive-check.ok")" "$RECOVERY_POINT_AGE"
		check_age base-backup "the newest Postgres base backup" \
			"$(age_of "$BACKUP_STATE/pg/backup-full.ok" "$BACKUP_STATE/pg/backup-diff.ok" "$BACKUP_STATE/pg/backup-incr.ok")" \
			"$BASE_BACKUP_AGE"
		check_age restore-drill "the last restore drill" \
			"$(age_of "$BACKUP_STATE/drills/latest.json")" "$RESTORE_DRILL_AGE" warn
		if grep -q '"status": "fail"' "$BACKUP_STATE/drills/latest.json" 2>/dev/null; then
			ops page restore-drill-failed "the last restore drill FAILED: see $BACKUP_STATE/drills/latest.json"
		fi
		if [ -f "$LITESTREAM_CONF" ] && ! systemctl is-active --quiet ghsci-litestream.service; then
			ops page identity-stream "ghsci-litestream.service is not running: identity changes are not leaving the box"
		fi
	fi
	# The local hourly identity snapshot, once its timer is on (the multi-user cutover).
	if systemctl is-enabled --quiet ghsci-auth-backup.timer 2>/dev/null; then
		check_age identity-archive "the newest local identity snapshot" \
			"$(age_of "$IDENTITY_ARCHIVE"/auth.sqlite.[0-9]*Z)" "$IDENTITY_ARCHIVE_AGE"
	fi
}

check_backups
exit 0
