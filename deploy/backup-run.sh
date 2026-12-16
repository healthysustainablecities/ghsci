#!/usr/bin/env bash
# Run pgBackRest, Litestream or rclone by hand exactly as the backup units do: as the
# tool's own user, with the systemd credentials, and never with a secret in
# argv, the environment of a shell, or a file.
#
#     sudo /opt/ghsci/deploy/backup-run.sh pgbackrest info
#     sudo /opt/ghsci/deploy/backup-run.sh pgbackrest stanza-create
#     sudo /opt/ghsci/deploy/backup-run.sh pgbackrest --delta --type=name --target=ghsci-pre-<id> --target-action=promote restore
#     sudo /opt/ghsci/deploy/backup-run.sh litestream restore -o <output> /mnt/work/ghsci/data/auth.sqlite
#     sudo /opt/ghsci/deploy/backup-run.sh litestream snapshots /mnt/work/ghsci/data/auth.sqlite
#     sudo /opt/ghsci/deploy/backup-run.sh rclone copy --ignore-existing grid: data:
#
# rclone gets --config, whose remotes are data: (the projects' files here) and
# grid: (their copy in the store). pgBackRest gets --config and --stanza=ghsci; Litestream gets -config, and for
# `restore` a config that carries the age identity as a variable the wrapper
# fills from the ghsci-backup-age-identity credential. Each run is a transient
# systemd unit (systemd-run --wait --pipe), which is what turns the root-only
# files under /etc/credstore into credentials the tool's user can read.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CREDSTORE="${GHSCI_CREDSTORE:-/etc/credstore}"
# Overridable only so tests can run this unprivileged.
WRAPPER="${GHSCI_BACKUP_WRAPPER:-/usr/local/lib/ghsci/with-backup-credentials}"
RUN_DIR="${GHSCI_RUN_DIR:-/run}"
BACKUP_ENV="${GHSCI_BACKUP_ENV:-/etc/ghsci-backup/backup.env}"
SERVICE_USER="${GHSCI_SERVICE_USER:-ghsci}"

die() {
	echo "FAIL: $*" >&2
	exit 1
}

[ "$(id -u)" -eq 0 ] || die "run as root: sudo $0 $*"
[ -x "$WRAPPER" ] || die "$WRAPPER is missing: run deploy/install-backups.sh first"
tool="${1:?usage: backup-run.sh pgbackrest|litestream|rclone <arguments>}"
shift

cleanup=""
trap 'if [ -n "$cleanup" ]; then rm -f "$cleanup"; fi' EXIT

case "$tool" in
	pgbackrest)
		user=postgres
		group=postgres
		credentials=(s3-key s3-secret cipher-pass)
		command=(/usr/bin/pgbackrest --config=/etc/ghsci-backup/pgbackrest.conf --stanza=ghsci "$@")
		;;
	litestream)
		user="$SERVICE_USER"
		group="$SERVICE_USER"
		credentials=(s3-key s3-secret age-identity)
		sub="${1:?usage: backup-run.sh litestream <restore|snapshots|generations|...> <arguments>}"
		shift
		config=/etc/ghsci-backup/litestream.yml
		if [ "$sub" = restore ]; then
			config="$(mktemp -p "$RUN_DIR" ghsci-litestream-restore.XXXXXX)"
			cleanup="$config"
			python3 "$HERE/backup_config.py" litestream-restore-config --env "$BACKUP_ENV" >"$config"
			chgrp "$group" "$config"
			chmod 0640 "$config"
		fi
		command=(/usr/bin/litestream "$sub" -config "$config" "$@")
		;;
	rclone)
		user="$SERVICE_USER"
		group="$SERVICE_USER"
		credentials=(s3-key s3-secret cipher-pass)
		command=(/usr/bin/rclone --config=/etc/ghsci-backup/rclone.conf "$@")
		;;
	*) die "unknown tool '$tool': pgbackrest, litestream or rclone" ;;
esac

properties=(-p "User=$user" -p "Group=$group")
for name in "${credentials[@]}"; do
	file="$CREDSTORE/ghsci-backup-$name"
	[ -s "$file" ] || die "$file is missing (docs/DEPLOY.md, 'What to provision')"
	properties+=(-p "LoadCredential=ghsci-backup-$name:$file")
done

systemd-run --quiet --wait --pipe --collect "${properties[@]}" "$WRAPPER" "${command[@]}"
