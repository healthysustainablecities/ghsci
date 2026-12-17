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
# either: backups older than the recovery point objective, a filling disk,
# memory pressure, a certificate about to expire, a database that has not been
# ready for fifteen minutes. Each is `warn` or `page`, logged to journald under
# `ghsci-ops` — a warning at most once an hour, a page at most every five
# minutes — so a condition that persists stays visible without flooding.
#
# Finally the HEARTBEATS (section 4), a dead man's switch: each tick tells a
# healthchecks.io-compatible endpoint the box is alive (GHSCI_HEARTBEAT_URL,
# at most once a minute) and whether any condition pages
# (GHSCI_OPS_HEARTBEAT_URL). When the pings stop — the box is down, this timer
# is gone — the endpoint raises the alert nothing here could. Both are off
# until /etc/ghsci/ops.env names the URLs (docs/DEPLOY.md, "Alerting").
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
GRID_FILES_AGE="3600 7200"          # newest copy of the grid files: the RPO too
IDENTITY_ARCHIVE_AGE="7200 14400"   # newest local identity snapshot (hourly)
RESTORE_DRILL_AGE="2592000 3888000" # last restore drill: 30 and 45 days

# Host conditions, all overridable from /etc/ghsci/ops.env (§8 thresholds).
# Disks: <path>:<warn %>:<page %>, space-separated; a path that does not exist
# is skipped, and an empty value checks none. /mnt/work is shared with other
# tenants: if it runs fuller than this by design, raise its numbers here rather
# than live with a page.
DISKS="${GHSCI_WATCHDOG_DISKS-/:70:85 /mnt/work:70:85}"
MEMINFO="${GHSCI_WATCHDOG_MEMINFO:-/proc/meminfo}"
PSI_MEMORY="${GHSCI_WATCHDOG_PSI_MEMORY:-/proc/pressure/memory}"
MEMORY_USED_PCT="${GHSCI_WATCHDOG_MEMORY_PCT:-85 95}" # host RAM in use: warn page
# PSI "full avg60": the share of the last minute in which EVERY runnable task
# was stalled on memory. 0 on a healthy box; this is thrashing, not "busy".
MEMORY_PSI_FULL="${GHSCI_WATCHDOG_MEMORY_PSI:-2 10}"
# The certificate the public URL actually serves, checked hourly. "none" disables.
MONITOR_BASE="${GHSCI_MONITOR_BASE:-https://ghsci.hpc4ai.unito.it}"
TLS_HOST="${GHSCI_WATCHDOG_TLS_HOST:-$(printf '%s' "$MONITOR_BASE" | sed -E 's#^[a-z]+://##; s#[:/].*$##')}"
TLS_PORT="${GHSCI_WATCHDOG_TLS_PORT:-443}"
TLS_DAYS="${GHSCI_WATCHDOG_TLS_DAYS:-21 7}" # certbot renews at 30 days left
TLS_EVERY_S="${GHSCI_WATCHDOG_TLS_EVERY_S:-3600}"
# /api/v1/ready failing this long pages (a long apply legitimately fails it briefly).
READY_PAGE_AFTER_S="${GHSCI_WATCHDOG_READY_PAGE_AFTER_S:-900}"
HEARTBEAT="${GHSCI_HEARTBEAT:-$(dirname "$0")/ghsci-heartbeat.sh}"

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
		ops warn backups-unconfigured "off-host backups are NOT configured ($BACKUP_ENV is missing): the project data has no copy off this box. docs/DEPLOY.md, 'Off-host backups'"
	else
		check_age recovery-point "the newest WAL archive proven off the box (the recovery point)" \
			"$(age_of "$BACKUP_STATE/pg/archive-check.ok")" "$RECOVERY_POINT_AGE"
		check_age base-backup "the newest Postgres base backup" \
			"$(age_of "$BACKUP_STATE/pg/backup-full.ok" "$BACKUP_STATE/pg/backup-diff.ok" "$BACKUP_STATE/pg/backup-incr.ok")" \
			"$BASE_BACKUP_AGE"
		check_age grid-files "the newest copy of the grid files" \
			"$(age_of "$BACKUP_STATE/grid/copy.ok")" "$GRID_FILES_AGE"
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

# at_least <value> <threshold>: integer or decimal comparison, value >= threshold.
at_least() { awk -v v="$1" -v t="$2" 'BEGIN { exit !(v + 0 >= t + 0) }'; }

check_disks() {
	local spec path warn page key avail pct
	for spec in $DISKS; do
		IFS=: read -r path warn page <<<"$spec"
		[ -d "$path" ] || continue
		read -r avail pct < <(df -P -k "$path" 2>/dev/null | awk 'NR == 2 { print $4, $5 }') || continue
		pct="${pct%\%}"
		case "$pct$warn$page$avail" in '' | *[!0-9]*) continue ;; esac
		key="disk$(printf '%s' "$path" | tr -c 'A-Za-z0-9\n' '-')"
		local free="$((avail / 1048576)) GiB free"
		if [ "$pct" -ge "$page" ]; then
			ops page "$key" "$path is $pct% full ($free; pages at $page%)"
		elif [ "$pct" -ge "$warn" ]; then
			ops warn "$key" "$path is $pct% full ($free; warns at $warn%)"
		fi
	done
}

check_memory() {
	local total avail used warn page full
	if [ -r "$MEMINFO" ]; then
		total="$(awk '/^MemTotal:/ { print $2 }' "$MEMINFO")"
		avail="$(awk '/^MemAvailable:/ { print $2 }' "$MEMINFO")"
		if [ -n "$total" ] && [ -n "$avail" ] && [ "$total" -gt 0 ]; then
			used=$((100 - avail * 100 / total))
			read -r warn page <<<"$MEMORY_USED_PCT"
			if [ "$used" -ge "$page" ]; then
				ops page memory "host memory is $used% in use ($((avail / 1048576)) GiB available; pages at $page%)"
			elif [ "$used" -ge "$warn" ]; then
				ops warn memory "host memory is $used% in use ($((avail / 1048576)) GiB available; warns at $warn%)"
			fi
		fi
	fi
	if [ -r "$PSI_MEMORY" ]; then
		full="$(awk '/^full/ { for (i = 1; i <= NF; i++) if ($i ~ /^avg60=/) { sub(/avg60=/, "", $i); print $i } }' "$PSI_MEMORY")"
		[ -n "$full" ] || return 0
		read -r warn page <<<"$MEMORY_PSI_FULL"
		if at_least "$full" "$page"; then
			ops page memory-pressure "memory pressure: every task stalled on memory for ${full}% of the last minute (pages at ${page}%) — the box is thrashing"
		elif at_least "$full" "$warn"; then
			ops warn memory-pressure "memory pressure: every task stalled on memory for ${full}% of the last minute (warns at ${warn}%)"
		fi
	fi
}

# The certificate the public URL serves (not the file on disk: nginx serves
# what it loaded, and a renewal it never reloaded expires all the same).
check_certificate() {
	local cache="$STATE_DIR/tls-not-after" not_after="" end days warn page
	[ "$TLS_HOST" != none ] && [ -n "$TLS_HOST" ] || return 0
	if [ -f "$cache" ] && [ $((NOW - $(stat -c %Y "$cache" 2>/dev/null || echo 0))) -lt "$TLS_EVERY_S" ]; then
		not_after="$(cat "$cache")"
	else
		command -v openssl >/dev/null 2>&1 || return 0
		not_after="$(timeout 15 openssl s_client -connect "$TLS_HOST:$TLS_PORT" -servername "$TLS_HOST" </dev/null 2>/dev/null \
			| openssl x509 -noout -enddate 2>/dev/null | sed -n 's/^notAfter=//p')"
		printf '%s\n' "$not_after" >"$cache" 2>/dev/null || true
	fi
	if [ -z "$not_after" ]; then
		ops warn tls-unreadable "could not read the TLS certificate $TLS_HOST:$TLS_PORT serves (the frontend monitor reports TLS failures)"
		return 0
	fi
	end="$(date -d "$not_after" +%s 2>/dev/null)" || return 0
	days=$(((end - NOW) / 86400))
	read -r warn page <<<"$TLS_DAYS"
	if [ "$days" -lt "$page" ]; then
		ops page tls-expiry "the TLS certificate for $TLS_HOST expires in $days day(s) ($not_after): is certbot renewing, and nginx reloading?"
	elif [ "$days" -lt "$warn" ]; then
		ops warn tls-expiry "the TLS certificate for $TLS_HOST expires in $days days ($not_after); certbot renews at 30"
	fi
}

# Readiness is log-only per tick (section 2). Failing for long is a page.
check_readiness() {
	local since="$STATE_DIR/ready-failing-since" first
	if [ -n "$ready_ok" ]; then
		rm -f "$since"
	elif [ -n "$health_ok" ]; then
		[ -f "$since" ] || echo "$NOW" >"$since"
		first="$(cat "$since" 2>/dev/null || echo "$NOW")"
		case "$first" in '' | *[!0-9]*) first="$NOW" ;; esac
		if [ $((NOW - first)) -ge "$READY_PAGE_AFTER_S" ]; then
			ops page readiness "/api/v1/ready has failed for $(human $((NOW - first))): the database is not serving (docs/DEPLOY.md, DB-deadlock recovery)"
		fi
	fi
}

if [ "$OPS_CHECKS" != "0" ]; then
	check_backups
	check_disks
	check_memory
	check_certificate
	check_readiness
fi

# --- 4) Heartbeats: off unless /etc/ghsci/ops.env names the URLs. ---
# Liveness is "this box and this API answer". The operational conditions get a
# check of their own when GHSCI_OPS_HEARTBEAT_URL is set, so a page that lasts
# for days cannot hide a box that then goes down. Without it they fail the
# liveness check instead: one check, louder than none.
if [ -x "$HEARTBEAT" ]; then
	summary=""
	for line in ${OPS_PAGE[@]+"${OPS_PAGE[@]}"}; do summary+="PAGE: $line"$'\n'; done
	for line in ${OPS_WARN[@]+"${OPS_WARN[@]}"}; do summary+="WARN: $line"$'\n'; done
	if [ -z "$health_ok" ]; then
		live=fail
		live_msg="liveness: ${HEALTH_URL} did not answer (${RETRIES}x >${TIMEOUT}s); ghsci-api restarted"
	else
		live=ok
		live_msg="ok${ready_ok:+, ready}"
	fi
	if "$HEARTBEAT" configured ops; then
		if [ "${#OPS_PAGE[@]}" -gt 0 ]; then
			"$HEARTBEAT" fail ops "$summary"
		else
			"$HEARTBEAT" ok ops "${summary:-no operational condition}"
		fi
	elif [ "${#OPS_PAGE[@]}" -gt 0 ] && [ "$live" = ok ]; then
		live=fail
		live_msg="$summary"
	fi
	"$HEARTBEAT" "$live" liveness "$live_msg"
fi
exit 0
