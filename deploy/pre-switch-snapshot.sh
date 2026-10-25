#!/usr/bin/env bash
# Take a snapshot before a release whose migrations the serving release has not
# applied. Called by switch.sh after the drain and before the API stops, so the
# state captured is the last one the serving release wrote.
#
#     deploy/pre-switch-snapshot.sh <candidate-release-dir> [<serving-release-dir>]
#
# Migrations apply forward when the new API starts and nothing reverses them,
# so the moment just before they run is the one a bad release needs back.
#
#   no new migrations             nothing to do
#   new identity migrations       a verified local snapshot (ghsci-auth-backup)
#   new Postgres migrations       an incremental backup to the off-host
#                                 repository, then a named restore point
#                                 (pg_create_restore_point) to restore to
#
# Backups configured: a snapshot that fails FAILS THE SWITCH, before anything
# has stopped — a release whose migrations cannot be undone does not ship
# without its way back. Not configured: it says so loudly and carries on (a
# missing configuration must not stop deploys). GHSCI_PRE_SWITCH_SNAPSHOT=skip
# is the explicit override, and it is loud too.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${1:?usage: pre-switch-snapshot.sh <candidate-release-dir> [<serving-release-dir>]}"
LIVE="${2:-}"
BACKUP_ENV="${GHSCI_BACKUP_ENV:-/etc/ghsci-backup/backup.env}"
STATE_DIR="${GHSCI_BACKUP_STATE_DIR:-/var/lib/ghsci-backup}"
MODE="${GHSCI_PRE_SWITCH_SNAPSHOT:-auto}"

say() { echo "==> $*"; }
warn() {
	echo "  !! $*" >&2
	if command -v logger >/dev/null 2>&1; then
		logger -t ghsci-switch -p daemon.warning "$*" || true
	fi
}
die() {
	echo "FAIL: $*" >&2
	exit 1
}

case "$MODE" in
	auto | skip) ;;
	*) die "GHSCI_PRE_SWITCH_SNAPSHOT must be auto or skip, got '$MODE'" ;;
esac

verdict="$(python3 "$HERE/migration_lint.py" compare --candidate "$TARGET" --live "$LIVE")" \
	|| die "could not compare the candidate's migrations with the serving release's"
# One id per line; empty when there is nothing new.
new="$(printf '%s' "$verdict" | python3 -c 'import json,sys; print("\n".join(json.load(sys.stdin)["new"]))')"
if [ -z "$new" ] || [ -z "$LIVE" ]; then
	# No serving release means a first install: there is nothing to roll back to.
	say "no migrations new to the serving release; no pre-switch snapshot needed"
	exit 0
fi
release="$(basename "$TARGET")"
say "the candidate applies $(printf '%s\n' "$new" | grep -c .) migration(s) the serving release has not:"
printf '%s\n' "$new" | sed 's/^/      /'

if [ "$MODE" = skip ]; then
	warn "GHSCI_PRE_SWITCH_SNAPSHOT=skip: switching to $release WITHOUT a pre-switch snapshot. Rolling back past its migrations means restoring the last nightly backup and replaying WAL."
	exit 0
fi

# Identity databases first: local, fast, and needs no off-host configuration.
# Best effort: Litestream (when configured) can also restore to any moment.
if printf '%s\n' "$new" | grep -qE '^embedded/(auth|control_sqlite)/'; then
	say "new identity migrations: taking a verified local identity snapshot"
	sudo -n systemctl start ghsci-auth-backup.service \
		|| warn "the local identity snapshot (ghsci-auth-backup.service) failed; see journalctl -u ghsci-auth-backup"
fi

if ! printf '%s\n' "$new" | grep -q '^postgres/'; then
	say "no new Postgres migrations; nothing to snapshot off-host"
	exit 0
fi

if [ ! -f "$BACKUP_ENV" ]; then
	warn "release $release applies new Postgres migrations, and off-host backups are NOT configured ($BACKUP_ENV is missing). There is no snapshot to roll back to: see docs/DEPLOY.md, 'Off-host backups'."
	exit 0
fi

setting() { sed -n "s/^$1=//p" "$BACKUP_ENV" | tail -n 1 | tr -d "\"'"; }
PG_PORT="$(setting GHSCI_BACKUP_PG_PORT)"
PG_PORT="${PG_PORT:-5433}"
stamp="$STATE_DIR/pg/backup-incr.ok"
before="$(date +%s)"

say "incremental backup to the off-host repository (admission stays blocked meanwhile)"
sudo -n systemctl start ghsci-pg-backup-incr.service \
	|| die "the pre-switch backup failed (journalctl -u ghsci-pg-backup-incr). Nothing was stopped;
   the serving release is unchanged. Fix the backup and re-run the deploy, or, knowingly,
   GHSCI_PRE_SWITCH_SNAPSHOT=skip."
# `systemctl start` also succeeds when a Condition skipped the unit, so the
# proof is the stamp the unit writes only after a successful backup.
after="$(stat -c %Y "$stamp" 2>/dev/null || echo 0)"
[ "$after" -ge "$before" ] || die "ghsci-pg-backup-incr.service did not run (a Condition skipped it?):
   $stamp was not refreshed. Re-run deploy/install-backups.sh, then the deploy."

# A named point to restore to: after the backup, so it is the newest state the
# serving release wrote. The WAL switch hands its segment to the archiver now
# rather than within archive_timeout.
name="ghsci-pre-$release"
name="${name:0:63}"
lsn="$(sudo -n -u postgres psql -p "$PG_PORT" -d postgres -XAtq -v ON_ERROR_STOP=1 \
	-c "SELECT pg_create_restore_point('$name')")" \
	|| die "could not create restore point $name; nothing was stopped"
sudo -n -u postgres psql -p "$PG_PORT" -d postgres -XAtq -c 'SELECT pg_switch_wal()' >/dev/null || true

record="$STATE_DIR/pre-switch/$release.json"
sudo -n install -d -m 0755 "$STATE_DIR/pre-switch" 2>/dev/null || mkdir -p "$STATE_DIR/pre-switch"
printf '{"release": "%s", "restore_point": "%s", "lsn": "%s", "at": "%s", "new_migrations": %s}\n' \
	"$release" "$name" "$lsn" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
	"$(printf '%s' "$verdict" | python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin)["new"]))')" \
	>"$record" || warn "could not write $record"
say "restore point $name at $lsn. To go back to it: docs/DEPLOY.md, 'Restoring the database'."
