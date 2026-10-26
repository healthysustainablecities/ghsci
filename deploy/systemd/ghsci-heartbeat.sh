#!/usr/bin/env bash
# Dead man's switch: tell a healthchecks.io-compatible endpoint that a check is
# ok or failing. If the pings stop (the box is down, the timer is gone, the
# network is cut), the endpoint raises the alert, which nothing on this box can.
#
#     ghsci-heartbeat.sh ok   <check> [message]    POST <url>       (body: message)
#     ghsci-heartbeat.sh fail <check> [message]    POST <url>/fail
#     ghsci-heartbeat.sh configured <check>        exit 0 iff <check> has a URL
#
# Checks and the settings that name their URLs (environment first, then
# /etc/ghsci/ops.env, which is parsed, never sourced):
#
#     liveness   GHSCI_HEARTBEAT_URL           the watchdog, every tick
#     ops        GHSCI_OPS_HEARTBEAT_URL       the watchdog's operational conditions
#     frontend   GHSCI_FRONTEND_HEARTBEAT_URL  the public frontend monitor
#
# OFF unless the check's URL is set: with no URL this does nothing, sends
# nothing and logs nothing. The URL is a secret of sorts (whoever has it can
# silence the alert), so ops.env is root-only.
#
# An unchanged state is re-sent at most once per interval (liveness 60 s, ops
# 300 s, frontend every call); a change of state is sent at once. A ping that
# does not get through is logged under ghsci-heartbeat at most hourly, and this
# never fails its caller: it exits 0 whatever happens.
set -uo pipefail

OPS_ENV="${GHSCI_OPS_ENV:-/etc/ghsci/ops.env}"
STATE_DIR="${GHSCI_HEARTBEAT_STATE_DIR:-/run/ghsci-heartbeat}"

kind="${1:-}"
check="${2:-}"
shift 2 2>/dev/null || shift $#
message="${*:-}"

# setting <NAME>: the environment's value, else ops.env's last assignment.
setting() {
	local name="$1" value="${!1:-}"
	if [ -z "$value" ] && [ -r "$OPS_ENV" ]; then
		value="$(sed -n "s/^[[:space:]]*\(export[[:space:]]\{1,\}\)\{0,1\}$name=//p" "$OPS_ENV" | tail -n 1)"
		value="${value%\"}"
		value="${value#\"}"
		value="${value%\'}"
		value="${value#\'}"
	fi
	printf '%s' "$value"
}

case "$check" in
	liveness) url="$(setting GHSCI_HEARTBEAT_URL)" interval="$(setting GHSCI_HEARTBEAT_INTERVAL_S)" default=60 ;;
	ops) url="$(setting GHSCI_OPS_HEARTBEAT_URL)" interval="$(setting GHSCI_OPS_HEARTBEAT_INTERVAL_S)" default=300 ;;
	frontend) url="$(setting GHSCI_FRONTEND_HEARTBEAT_URL)" interval="$(setting GHSCI_FRONTEND_HEARTBEAT_INTERVAL_S)" default=0 ;;
	*)
		echo "usage: $0 ok|fail|configured liveness|ops|frontend [message]" >&2
		exit 0
		;;
esac
case "$url" in
	'') [ "$kind" = configured ] && exit 1 ;;
	http://* | https://*) [ "$kind" = configured ] && exit 0 ;;
	*)
		logger -t ghsci-heartbeat -p daemon.warning "the $check heartbeat URL is not http(s); ignoring it" 2>/dev/null || true
		[ "$kind" = configured ] && exit 1
		url=""
		;;
esac
[ -n "$url" ] || exit 0
case "$kind" in
	ok) target="$url" ;;
	fail) target="${url%/}/fail" ;;
	*) exit 0 ;;
esac
case "${interval:-}" in '' | *[!0-9]*) interval="$default" ;; esac

mkdir -p "$STATE_DIR" 2>/dev/null || true
state="$STATE_DIR/$check"
now="$(date +%s)"
last_kind="" last_at=0
if [ -r "$state" ]; then read -r last_kind last_at <"$state" || true; fi
case "$last_at" in '' | *[!0-9]*) last_at=0 ;; esac
if [ "$kind" = "$last_kind" ] && [ $((now - last_at)) -lt "$interval" ]; then
	exit 0
fi

body="$(printf '%s\n%s %s\n' "${message:-$kind}" "$(hostname 2>/dev/null || echo host)" "$(date -u +%Y-%m-%dT%H:%M:%SZ)")"
if printf '%s' "$body" | head -c 10000 | curl -fsS -m 10 --retry 2 --retry-delay 1 \
	-H 'Content-Type: text/plain' --data-binary @- -o /dev/null "$target" 2>/dev/null; then
	printf '%s %s\n' "$kind" "$now" >"$state" 2>/dev/null || true
else
	rc=$?
	warned="$STATE_DIR/$check.unreachable"
	last_warned="$(cat "$warned" 2>/dev/null || echo 0)"
	case "$last_warned" in '' | *[!0-9]*) last_warned=0 ;; esac
	if [ $((now - last_warned)) -ge 3600 ]; then
		logger -t ghsci-heartbeat -p daemon.warning \
			"could not reach the $check heartbeat endpoint (curl exit $rc); the endpoint will report this check as down" 2>/dev/null || true
		echo "$now" >"$warned" 2>/dev/null || true
	fi
fi
exit 0
