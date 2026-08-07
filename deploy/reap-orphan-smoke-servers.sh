#!/usr/bin/env bash
# GHSCI — reap orphaned smoke-test servers left behind by release.sh.
#
# `release.sh` step 10 starts a real uvicorn to smoke-test a candidate release.
# It used to background that server from a subshell WITHOUT `exec`, so `$!` named
# the subshell and `cleanup`'s `kill "$SMOKE_PID"` reaped the wrapper while
# uvicorn was orphaned to init — still holding open the release tree it was
# started from, which pruning had since unlinked, so that disk was never given
# back. Nothing reported it: $SMOKE_DIR was removed and the trap returned 0.
# Found in production at 23 strays, ~6 GiB RSS, 9 GiB of pinned deleted releases,
# the oldest seven days up.
#
# release.sh now execs, so this should find nothing. It exists because that is
# not the only way to strand one — a SIGKILLed release, an OOM-killed runner, or
# a box rebooted mid-deploy all leave the same debris, and the failure is
# invisible until something runs out. Keep it as the thing you run when
# `pgrep -c uvicorn` looks wrong.
#
# Usage (on the server):  sudo /opt/ghsci/deploy/reap-orphan-smoke-servers.sh [--dry-run]
#   --dry-run / -n   list what would be killed and exit
set -euo pipefail

APP_DIR="${GHSCI_APP_DIR:-/opt/ghsci}"
# Smoke servers name their uvicorn inside the RELEASE; the live unit's ExecStart
# names it under `current/`. That alone excludes production — but the pattern is
# not the guard. The MainPID filter below is, because a future ExecStart that
# resolved the symlink would silently bring the live server into this pattern.
PATTERN='releases/[^ ]*/venv/bin/uvicorn'
DRY=0

case "${1:-}" in
--dry-run | -n) DRY=1 ;;
"") ;;
*)
	echo "usage: $0 [--dry-run]" >&2
	exit 2
	;;
esac

say() { echo "==> $*"; }
die() {
	echo "FAIL: $*" >&2
	exit 1
}

[ "$(id -u)" -eq 0 ] || die "run as root: sudo $0 ${*:-}"

# A deploy in flight has a LEGITIMATE smoke server matching $PATTERN, and killing
# it fails that release. Take the same lock deploy.sh serialises on: if we get it,
# no deploy is running, and holding it until exit stops one from starting mid-reap.
exec 9>"$APP_DIR/.deploy.lock"
flock -n 9 || die "a deploy holds $APP_DIR/.deploy.lock — its smoke server is not an orphan"

LIVE="$(systemctl show ghsci-api -p MainPID --value 2>/dev/null || echo 0)"
[ -n "$LIVE" ] || LIVE=0

# Explicit list minus the live PID, rather than trusting $PATTERN to exclude it.
mapfile -t PIDS < <(pgrep -f "$PATTERN" 2>/dev/null | grep -vx "$LIVE" || true)

if [ "${#PIDS[@]}" -eq 0 ]; then
	say "no orphaned smoke servers (live server is PID $LIVE)"
	exit 0
fi

say "${#PIDS[@]} orphan(s); live server PID $LIVE is excluded"
for p in "${PIDS[@]}"; do
	printf '    %s  up %s  rss %s KiB\n' \
		"$p" "$(ps -o etime= -p "$p" | tr -d ' ')" "$(ps -o rss= -p "$p" | tr -d ' ')"
done

if [ "$DRY" -eq 1 ]; then
	say "--dry-run: nothing killed"
	exit 0
fi

BEFORE="$(df --output=avail -BM / | tail -1 | tr -dc '0-9')"

say "sending TERM"
kill "${PIDS[@]}" 2>/dev/null || true
# Deleted-but-open release trees are only reclaimed once the last fd closes, so
# wait for the processes to actually go before measuring anything.
for _ in $(seq 1 10); do
	sleep 1
	mapfile -t PIDS < <(pgrep -f "$PATTERN" 2>/dev/null | grep -vx "$LIVE" || true)
	[ "${#PIDS[@]}" -eq 0 ] && break
done

if [ "${#PIDS[@]}" -gt 0 ]; then
	say "${#PIDS[@]} ignored TERM; sending KILL"
	kill -9 "${PIDS[@]}" 2>/dev/null || true
	sleep 2
	mapfile -t PIDS < <(pgrep -f "$PATTERN" 2>/dev/null | grep -vx "$LIVE" || true)
	[ "${#PIDS[@]}" -eq 0 ] || die "${#PIDS[@]} still alive after KILL: ${PIDS[*]}"
fi

AFTER="$(df --output=avail -BM / | tail -1 | tr -dc '0-9')"
say "reaped. reclaimed $((AFTER - BEFORE)) MiB on /"

systemctl is-active --quiet ghsci-api \
	&& say "ghsci-api still active (PID $(systemctl show ghsci-api -p MainPID --value))" \
	|| echo "  !! ghsci-api is NOT active — this script did not touch it, check journalctl" >&2
