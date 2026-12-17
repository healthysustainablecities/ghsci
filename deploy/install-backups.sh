#!/usr/bin/env bash
# Install the off-host backup configuration. Root, idempotent, file-level only.
#
#     sudo /opt/ghsci/deploy/install-backups.sh [--dry-run]
#
# Reads /etc/ghsci-backup/backup.env (the one file an operator edits; template:
# deploy/backup/backup.env.example), checks the systemd credentials and the
# binaries are there, installs the credentials wrapper, and renders:
#
#   /etc/ghsci-backup/pgbackrest.conf
#   /etc/ghsci-backup/litestream.yml            (unless IDENTITY_STREAM=off)
#   /etc/ghsci-backup/rclone.conf
#   /etc/postgresql/<v>/<cluster>/conf.d/ghsci-archive.conf
#   /etc/systemd/system/postgresql@<v>-<cluster>.service.d/ghsci-backup-credentials.conf
#
# It restarts nothing and enables nothing. Turning archiving on needs a Postgres
# restart, which is the operator's call; this script says when one is due. The
# order of the remaining steps (stanza-create, the first full backup, the
# timers, Litestream, the first drill) is in docs/DEPLOY.md, "Off-host backups".
#
# Re-run it after editing backup.env, or after a release changes the templates.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKUP_ENV="${GHSCI_BACKUP_ENV:-/etc/ghsci-backup/backup.env}"
CREDSTORE="${GHSCI_CREDSTORE:-/etc/credstore}"
WRAPPER=/usr/local/lib/ghsci/with-backup-credentials
DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

say() { echo "==> $*"; }
die() {
	echo "FAIL: $*" >&2
	exit 1
}
run() {
	if [ "$DRY_RUN" = 1 ]; then
		echo "    would run: $*"
	else
		"$@"
	fi
}

[ "$(id -u)" -eq 0 ] || die "run as root: sudo $0"

[ -f "$BACKUP_ENV" ] || die "$BACKUP_ENV does not exist. Start from
   $HERE/backup/backup.env.example (it holds no secrets):
     sudo install -d -m 0755 /etc/ghsci-backup
     sudo install -m 0644 $HERE/backup/backup.env.example $BACKUP_ENV
   then fill it in and re-run this script."

say "checking $BACKUP_ENV"
python3 "$HERE/backup_config.py" check --env "$BACKUP_ENV" >/dev/null \
	|| die "fix $BACKUP_ENV (the line above says what) and re-run"
setting() { sed -n "s/^$1=//p" "$BACKUP_ENV" | tail -n 1 | tr -d "\"'"; }
STREAM="$(setting GHSCI_BACKUP_IDENTITY_STREAM)"
STREAM="${STREAM:-litestream}"
PG_PORT="$(setting GHSCI_BACKUP_PG_PORT)"
PG_PORT="${PG_PORT:-5433}"
PG_VERSION="$(setting GHSCI_BACKUP_PG_VERSION)"
PG_VERSION="${PG_VERSION:-17}"
PG_CLUSTER="$(setting GHSCI_BACKUP_PG_CLUSTER)"
PG_CLUSTER="${PG_CLUSTER:-main}"

say "checking the systemd credentials in $CREDSTORE"
missing=""
for name in ghsci-backup-s3-key ghsci-backup-s3-secret ghsci-backup-cipher-pass \
	ghsci-backup-grid-pass; do
	file="$CREDSTORE/$name"
	if [ ! -s "$file" ]; then
		missing="$missing $name"
		continue
	fi
	mode="$(stat -c '%a %U' "$file")"
	[ "$mode" = "600 root" ] || die "$file is '$mode'; credentials must be 0600 root:
     sudo chown root:root $file && sudo chmod 0600 $file"
done
[ -z "$missing" ] || die "missing credential(s):$missing. Each is one root-only file:
     sudo install -d -m 0700 $CREDSTORE
     sudo sh -c 'umask 077; printf %s \"<value>\" > $CREDSTORE/<name>'
   (docs/DEPLOY.md, 'What to provision')"
if [ ! -s "$CREDSTORE/ghsci-backup-age-identity" ] && [ "$STREAM" = litestream ]; then
	echo "  !! $CREDSTORE/ghsci-backup-age-identity is missing. Replication does not need it"
	echo "     (it encrypts to the public recipient), but the restore drill and every"
	echo "     identity restore do. Install it before the first drill." >&2
fi

say "checking the binaries"
command -v pgbackrest >/dev/null 2>&1 || [ -x /usr/bin/pgbackrest ] \
	|| die "pgbackrest is not installed: sudo apt-get install pgbackrest (from apt.postgresql.org, like Postgres itself)"
echo "    $(/usr/bin/pgbackrest version)"
if [ "$STREAM" = litestream ]; then
	[ -x /usr/bin/litestream ] || die "litestream is not installed — see docs/DEPLOY.md for the pinned v0.3.13 package and its sha256"
	version="$(/usr/bin/litestream version 2>/dev/null || true)"
	echo "    litestream $version"
	[ "$version" = "v0.3.13" ] || echo "  !! litestream is $version, not the pinned v0.3.13. The rendered config and its age encryption are written for 0.3; check both before trusting replicas." >&2
fi
[ -x /usr/bin/rclone ] || die "rclone is not installed: sudo apt-get install rclone"
# The wrapper gives rclone the passphrase on stdin, which an old rclone does not
# read: it would encrypt with the password "-".
[ "$(/usr/bin/rclone reveal "$(echo probe | /usr/bin/rclone obscure -)")" = probe ] \
	|| die "this rclone does not read a password from stdin: install a newer one"

say "installing $WRAPPER"
run install -D -m 0755 -o root -g root "$HERE/systemd/ghsci-with-backup-credentials.sh" "$WRAPPER"
run install -d -m 0755 -o root -g root /var/lib/ghsci-backup
run install -d -m 0750 -o postgres -g postgres /var/spool/pgbackrest /var/log/pgbackrest

say "rendering the configuration"
if [ "$DRY_RUN" = 1 ]; then
	python3 "$HERE/backup_config.py" check --env "$BACKUP_ENV"
else
	python3 "$HERE/backup_config.py" render --env "$BACKUP_ENV" --root /
	systemctl daemon-reload
fi

archive_mode="$(sudo -n -u postgres psql -p "$PG_PORT" -d postgres -XAtqc 'SHOW archive_mode' 2>/dev/null || echo unknown)"
echo
if [ "$archive_mode" = "on" ]; then
	say "archive_mode is already on. Configuration installed."
else
	say "archive_mode is '$archive_mode'. Archiving starts only after a Postgres restart,"
	echo "    which stops every connection (and so any apply in flight). In a quiet moment:"
	echo "      sudo systemctl restart postgresql@$PG_VERSION-$PG_CLUSTER"
fi
echo "    Next steps, in order: docs/DEPLOY.md, \"Off-host backups\"."
