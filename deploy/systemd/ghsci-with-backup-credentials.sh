#!/usr/bin/env bash
# Export the off-host backup secrets that systemd handed this process as
# credentials, then exec the command.
#
#     ghsci-with-backup-credentials.sh [--credentials-dir DIR] [--] command args...
#
# Installed by deploy/install-backups.sh as /usr/local/lib/ghsci/with-backup-credentials
# (root-owned, outside /opt/ghsci): the Postgres server runs it as `postgres`
# for every archive_command, and postgres cannot traverse /opt/ghsci/deploy.
#
# The secrets never sit in a config file, an environment file or argv. Each is
# a root-only file under /etc/credstore that systemd copies, per unit, into a
# private directory only that unit's user can read ($CREDENTIALS_DIRECTORY).
# Postgres runs archive_command as a child of the postmaster, so it names that
# directory explicitly with --credentials-dir; $CREDENTIALS_DIRECTORY wins when
# it is set, because then it is this unit's own.
#
# A missing credential is reported and the command still runs. That matters for
# archive_command above all: pgBackRest's archive-push-queue-max is what keeps
# a WAL backlog from filling the disk, and it only acts if pgBackRest runs. A
# wrapper that refused to start would leave Postgres retrying forever while
# pg_wal grew. pgBackRest itself then fails loudly on the missing secret, the
# archive check stops passing, and the watchdog's recovery-point alarm fires.
set -uo pipefail

dir="${CREDENTIALS_DIRECTORY:-}"
if [ "${1:-}" = "--credentials-dir" ]; then
	[ -n "$dir" ] || dir="${2:-}"
	shift 2 || shift $#
fi
if [ "${1:-}" = "--" ]; then shift; fi
[ $# -gt 0 ] || {
	echo "usage: $0 [--credentials-dir DIR] [--] command args..." >&2
	exit 64
}

# credential <name>: the file's content, without a trailing newline.
credential() {
	local file="$dir/$1"
	[ -n "$dir" ] && [ -r "$file" ] || return 1
	local value
	value="$(cat "$file")" || return 1
	printf '%s' "$value"
}

# export_from <name> <variable>...: every variable gets the credential's value;
# a credential this unit was not given is simply skipped (Litestream is never
# handed the pgBackRest passphrase, and only a restore gets the age identity).
export_from() {
	local name="$1" value var
	shift
	value="$(credential "$name")" && [ -n "$value" ] || return 1
	for var in "$@"; do export "$var=$value"; done
}

export_from ghsci-backup-s3-key PGBACKREST_REPO1_S3_KEY LITESTREAM_ACCESS_KEY_ID \
	RCLONE_CONFIG_STORE_ACCESS_KEY_ID || missing="ghsci-backup-s3-key"
export_from ghsci-backup-s3-secret PGBACKREST_REPO1_S3_KEY_SECRET LITESTREAM_SECRET_ACCESS_KEY \
	RCLONE_CONFIG_STORE_SECRET_ACCESS_KEY \
	|| missing="${missing:-} ghsci-backup-s3-secret"
export_from ghsci-backup-cipher-pass PGBACKREST_REPO1_CIPHER_PASS || true
export_from ghsci-backup-age-identity LITESTREAM_AGE_IDENTITY || true
# rclone takes a password only in its own encoding. Without one it refuses the
# encrypted remote, so nothing is ever sent in the clear.
if [ "${1##*/}" = rclone ] && value="$(credential ghsci-backup-cipher-pass)" && [ -n "$value" ]; then
	RCLONE_CONFIG_GRID_PASSWORD="$(printf '%s\n' "$value" | "$1" obscure -)"
	export RCLONE_CONFIG_GRID_PASSWORD
fi

# Every caller needs the S3 pair; say so when it is not there.
if [ -n "${missing:-}" ]; then
	echo "with-backup-credentials: no ${missing# } in '${dir:-<no credentials directory>}' — running $1 without it" >&2
fi
exec "$@"
