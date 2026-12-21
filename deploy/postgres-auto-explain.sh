#!/usr/bin/env bash
# GHSCI — slow-query plan logging (auto_explain) for the production database.
#
# Logs the execution plan of any statement in the GHSCI database that runs
# longer than a threshold, so the next slow query arrives with its plan instead
# of needing someone on the box to reproduce it. Every setting lives in this
# file and `apply` converges the database to it; nothing is set by hand.
#
# Scoped to one database with ALTER DATABASE, never ALTER SYSTEM: the cluster
# also hosts CI's certification database, whose plans would otherwise fill the
# same log. shared_preload_libraries (pg_stat_statements) is never touched.
#
# Two profiles:
#   permanent   a cheap tripwire: 60 s, no ANALYZE.
#   diagnostic  temporary, for a measured window: 5 s, ANALYZE without per-node
#               timing (the expensive part), buffers and WAL. It reverts itself
#               to `permanent` when the window ends.
# Parameter values are never logged (log_parameter_max_length = 0): GHSCI binds
# arrays of millions of UUIDs, geometries and JSON documents, which would flood
# the log and copy project data into it.
#
# auto_explain logs statements that COMPLETE. A statement that is cancelled or
# times out is never explained; the apply worker's 30-minute statement timeout
# covers those, and the server log keeps their text.
#
# New sessions pick the settings up and existing ones keep the old ones: the
# API's pooled connections recycle within an hour or on the next deploy, and an
# apply worker opens fresh ones per run. `verify` lists the sessions that
# predate a change.
#
# Usage (on the server, as root):
#   postgres-auto-explain.sh apply permanent
#   postgres-auto-explain.sh apply diagnostic [minutes]   (default 60)
#   postgres-auto-explain.sh verify [permanent|diagnostic]
#   postgres-auto-explain.sh remove
set -euo pipefail

DB="${GHSCI_PG_DATABASE:-ghsci}"
PORT="${GHSCI_PG_PORT:-5433}"
APP_DIR="${GHSCI_APP_DIR:-/opt/ghsci}"
SERVICE_USER="${GHSCI_SERVICE_USER:-ghsci}"
LOG_DIR="${GHSCI_PG_LOG_DIR:-/var/log/postgresql}"
# The diagnostic profile logs every statement over 5 s; refuse it on a disk
# that cannot take a busy window. (The host's root filesystem has run at 96%.)
MIN_FREE_KB=$((2 * 1024 * 1024))

# name=value, values in the units pg_settings reports (durations in ms), so
# `verify` compares exact strings.
PERMANENT=(
	"auto_explain.log_min_duration=60000"
	"auto_explain.log_analyze=off"
	"auto_explain.log_timing=off"
	"auto_explain.log_buffers=off"
	"auto_explain.log_wal=off"
	"auto_explain.log_parameter_max_length=0"
	"auto_explain.log_format=json"
	"auto_explain.log_nested_statements=off"
)
DIAGNOSTIC=(
	"auto_explain.log_min_duration=5000"
	"auto_explain.log_analyze=on"
	"auto_explain.log_timing=off"
	"auto_explain.log_buffers=on"
	"auto_explain.log_wal=on"
	"auto_explain.log_parameter_max_length=0"
	"auto_explain.log_format=json"
	"auto_explain.log_nested_statements=off"
)

if [ "$(id -u)" -ne 0 ]; then
	echo "run as root: $0 ${*:-}" >&2
	exit 1
fi

psql_db() {
	sudo -n -u postgres psql -p "$PORT" -d "$DB" -X -q -At -v ON_ERROR_STOP=1 "$@"
}

# One query as the API connects. systemd reads the .env and drops to the service
# user, as it does for ghsci-api: a DSN there may hold escapes (`\&`) that only
# systemd undoes, and one that names no user connects as whoever runs psql.
# shellcheck disable=SC2016  # expanded by the inner sh, in the unit
psql_app() {
	systemd-run --quiet --wait --pipe --collect --uid="$SERVICE_USER" \
		-p EnvironmentFile="$APP_DIR/.env" \
		sh -c 'exec psql "${GHSCI_STORAGE__APP_DSN:-${GHSCI_STORAGE__DSN:?not set in .env}}" -X -q -At -c "$1"' \
		sh "$1"
}

# The postgres database: a preload list set on $DB never applies here, so a
# list that stops sessions in $DB from starting can still be undone.
psql_admin() {
	sudo -n -u postgres psql -p "$PORT" -d postgres -X -q -At -v ON_ERROR_STOP=1 "$@"
}

profile() {
	case "$1" in
	permanent) printf '%s\n' "${PERMANENT[@]}" ;;
	diagnostic) printf '%s\n' "${DIAGNOSTIC[@]}" ;;
	*)
		echo "unknown profile: $1 (permanent or diagnostic)" >&2
		exit 2
		;;
	esac
}

db_preload_list() {
	psql_admin -c "SELECT split_part(c, '=', 2)
		FROM pg_db_role_setting s, unnest(s.setconfig) AS c
		WHERE s.setdatabase = (SELECT oid FROM pg_database WHERE datname = '$DB')
		AND s.setrole = 0 AND c LIKE 'session_preload_libraries=%'"
}

# The database's own preload list if it has one, else the server's: the list
# auto_explain joins, never replaces.
preload_list() {
	local db_level
	db_level="$(db_preload_list)"
	if [ -n "$db_level" ]; then
		echo "$db_level"
	else
		psql_db -c "SHOW session_preload_libraries"
	fi
}

# One quoted literal per library. A single 'a,b' literal would name one library
# called "a,b", and no new session in the database could start.
sql_list() {
	local IFS=, item out=""
	for item in ${1//[ \"]/}; do
		out="${out:+$out, }'$item'"
	done
	echo "$out"
}

set_preload_list() {
	if [ -n "${1//[ \"]/}" ]; then
		psql_admin -c "ALTER DATABASE \"$DB\" SET session_preload_libraries = $(sql_list "$1")"
	else
		psql_admin -c "ALTER DATABASE \"$DB\" RESET session_preload_libraries"
	fi
}

apply() {
	local name=$1 window=${2:-60} before libs setting free
	profile "$name" >/dev/null
	if [ "$name" = diagnostic ]; then
		free="$(df -Pk "$LOG_DIR" | awk 'NR == 2 {print $4}')"
		if [ "$free" -lt "$MIN_FREE_KB" ]; then
			echo "refusing the diagnostic profile: $((free / 1024)) MiB free under $LOG_DIR" >&2
			exit 1
		fi
	fi
	# A preload library that fails to load would make every new connection to
	# the database fail, so prove it loads first.
	psql_db -c "LOAD 'auto_explain'"
	before="$(db_preload_list)"
	libs="$(preload_list)"
	libs="${libs//[ \"]/}"
	case ",$libs," in
	*,auto_explain,*) ;;
	*) libs="${libs:+$libs,}auto_explain" ;;
	esac
	set_preload_list "$libs"
	if ! psql_db -c "SELECT 1" >/dev/null; then
		set_preload_list "$before"
		echo "new sessions in $DB failed to start with session_preload_libraries = $libs; restored '$before'" >&2
		exit 1
	fi
	while IFS= read -r setting; do
		psql_db -c "ALTER DATABASE \"$DB\" SET ${setting%%=*} = '${setting#*=}'"
	done < <(profile "$name")
	if [ "$name" = diagnostic ]; then
		systemd-run --unit="ghsci-auto-explain-revert-$(date +%s)" \
			--on-active="${window}m" "$(readlink -f "$0")" apply permanent
		echo "diagnostic profile active; it reverts to permanent in ${window} min"
	fi
	echo "applied the $name profile to database $DB; new sessions pick it up"
}

# Checked from a session like the application's own (its DSN, so its role), so
# a role-level override would show here.
verify() {
	local name=${1:-permanent} expected actual setting failed=0
	while IFS= read -r setting; do
		expected="${setting#*=}"
		actual="$(psql_app \
			"SELECT setting FROM pg_settings WHERE name = '${setting%%=*}'")"
		if [ "$actual" != "$expected" ]; then
			echo "MISMATCH ${setting%%=*}: '$actual', expected '$expected'"
			failed=1
		fi
	done < <(profile "$name")
	echo "sessions to recycle if they started before the last apply:"
	psql_app "SELECT application_name || '  ' || backend_start
		FROM pg_stat_activity WHERE datname = current_database()
		AND application_name LIKE 'ghsci%' ORDER BY backend_start"
	echo "free under $LOG_DIR: $(df -Ph "$LOG_DIR" | awk 'NR == 2 {print $4}')"
	if [ "$failed" -ne 0 ]; then
		exit 1
	fi
	echo "the $name profile is in effect for new sessions"
}

remove() {
	local libs setting
	libs="$(preload_list)"
	set_preload_list "$(echo ",${libs//[ \"]/}," | sed 's/,auto_explain,/,/; s/^,//; s/,$//')"
	while IFS= read -r setting; do
		psql_db -c "ALTER DATABASE \"$DB\" RESET ${setting%%=*}"
	done < <(profile permanent)
	echo "auto_explain removed from database $DB; new sessions run without it"
}

case "${1:-}" in
apply) apply "${2:?profile: permanent or diagnostic}" "${3:-60}" ;;
verify) verify "${2:-permanent}" ;;
remove) remove ;;
*)
	echo "usage: $0 apply permanent|diagnostic [minutes] | verify [profile] | remove" >&2
	exit 2
	;;
esac
