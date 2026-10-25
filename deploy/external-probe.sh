#!/usr/bin/env bash
# Probe GHSCI from ANOTHER host and report to a heartbeat endpoint.
#
#     GHSCI_PROBE_BASE=https://ghsci.hpc4ai.unito.it \
#     GHSCI_PROBE_HEARTBEAT_URL=https://hc-ping.com/<uuid> \
#       external-probe.sh
#
# Everything on the GHSCI box — the watchdog, the frontend monitor, the CI
# runners ops-status.yml runs on — goes down with it. This runs somewhere else
# (a second VM, a workstation that is always on, any cron) and checks what a
# user would see:
#
#   /api/v1/health   200 with a code_version        (the API is up)
#   /api/v1/ready    200 "ready"                     (the database answers)
#   /                200 text/html, the built shell  (nginx, TLS, the SPA)
#   the certificate  more than GHSCI_PROBE_TLS_DAYS (14) days left
#
# All good: a ping to the heartbeat URL. Anything wrong: <url>/fail, with what
# failed in the body. If this host or its network dies the pings stop, and the
# endpoint alerts on that too. /api/v1/ready legitimately fails for a moment
# under a heavy apply, so it must fail GHSCI_PROBE_READY_FAILURES (3) runs in a
# row before it counts. Exit status: 0 ok, 1 failing.
#
# Standalone on purpose (bash, curl, openssl, nothing from the repository) so
# it is one file to copy. deploy/external-probe/ has a systemd unit and timer.
set -uo pipefail

BASE="${GHSCI_PROBE_BASE:-https://ghsci.hpc4ai.unito.it}"
BASE="${BASE%/}"
URL="${GHSCI_PROBE_HEARTBEAT_URL:-}"
TIMEOUT="${GHSCI_PROBE_TIMEOUT:-15}"
TLS_DAYS="${GHSCI_PROBE_TLS_DAYS:-14}"
READY_FAILURES="${GHSCI_PROBE_READY_FAILURES:-3}"
STATE_DIR="${GHSCI_PROBE_STATE_DIR:-${STATE_DIRECTORY:-/var/tmp/ghsci-external-probe}}"

problems=()
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

get() { # get <path> <out> [curl args]: prints the HTTP status, 000 when nothing answered
	local path="$1" out="$2" code
	shift 2
	# curl prints the write-out even when it fails, so no `|| echo 000` here.
	code="$(curl -sS -m "$TIMEOUT" "$@" -o "$out" -D "$tmp/headers" -w '%{http_code}' "$BASE$path" 2>"$tmp/err")"
	printf '%s' "${code:-000}"
}

status="$(get /api/v1/health "$tmp/health")"
if [ "$status" != 200 ]; then
	problems+=("GET /api/v1/health answered $status $(tr -d '\n' <"$tmp/err" 2>/dev/null)")
elif ! grep -q '"code_version"' "$tmp/health"; then
	problems+=("GET /api/v1/health is 200 but not the API's health document")
fi

mkdir -p "$STATE_DIR" 2>/dev/null || true
streak_file="$STATE_DIR/ready-failures"
status="$(get /api/v1/ready "$tmp/ready")"
if [ "$status" = 200 ] && grep -q '"ready"' "$tmp/ready"; then
	echo 0 >"$streak_file" 2>/dev/null || true
else
	streak="$(cat "$streak_file" 2>/dev/null || echo 0)"
	case "$streak" in '' | *[!0-9]*) streak=0 ;; esac
	streak=$((streak + 1))
	echo "$streak" >"$streak_file" 2>/dev/null || true
	if [ "$streak" -ge "$READY_FAILURES" ]; then
		problems+=("GET /api/v1/ready answered $status $streak runs in a row: the database is not serving")
	fi
fi

status="$(get / "$tmp/shell" -H 'Accept: text/html')"
if [ "$status" != 200 ]; then
	problems+=("GET / answered $status")
elif ! grep -qi '^content-type: *text/html' "$tmp/headers"; then
	problems+=("GET / is not text/html")
elif ! grep -q 'data-sveltekit\|/_app/immutable/' "$tmp/shell"; then
	problems+=("GET / is not the built SPA shell")
fi

case "$BASE" in
	https://*)
		host="${BASE#https://}"
		host="${host%%/*}"
		port=443
		case "$host" in *:*) port="${host##*:}" host="${host%%:*}" ;; esac
		not_after="$(timeout "$TIMEOUT" openssl s_client -connect "$host:$port" -servername "$host" </dev/null 2>/dev/null |
			openssl x509 -noout -enddate 2>/dev/null | sed -n 's/^notAfter=//p')"
		if [ -z "$not_after" ]; then
			problems+=("could not read the TLS certificate of $host:$port")
		elif end="$(date -d "$not_after" +%s 2>/dev/null)"; then
			days=$(((end - $(date +%s)) / 86400))
			[ "$days" -ge "$TLS_DAYS" ] || problems+=("the TLS certificate expires in $days day(s) ($not_after)")
		fi
		;;
esac

if [ "${#problems[@]}" -eq 0 ]; then
	report="ok: health, ready and the SPA shell from $(hostname 2>/dev/null || echo this host)"
	target="$URL"
	rc=0
else
	report="$(printf 'FAIL: %s\n' "${problems[@]}")"
	target="${URL%/}/fail"
	rc=1
fi
echo "$report"
if [ -n "$URL" ]; then
	printf '%s\n%s %s\n' "$report" "$BASE" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" | head -c 10000 |
		curl -fsS -m 10 --retry 2 --retry-delay 1 --data-binary @- -o /dev/null "$target" \
		|| echo "could not reach the heartbeat endpoint; it will report this probe as down" >&2
fi
exit "$rc"
