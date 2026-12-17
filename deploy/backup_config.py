#!/usr/bin/env python3
"""Render the off-host backup configuration from one settings file.

    python3 deploy/backup_config.py check  --env /etc/ghsci-backup/backup.env
    python3 deploy/backup_config.py render --env /etc/ghsci-backup/backup.env [--root /]
    python3 deploy/backup_config.py status [--env ...] [--state-dir /var/lib/ghsci-backup]

``backup.env`` is the only file an operator edits; everything pgBackRest,
Litestream, rclone, Postgres and systemd read is rendered from it, so the files
cannot disagree about a bucket, a port or a path. It holds nothing secret: the
S3 key, its secret and the two passphrases are systemd credentials (root-
only files under /etc/credstore), loaded per unit.

Rendering refuses anything that would quietly weaken a backup: a value with a
dollar sign (Litestream expands those), an encryption setting turned off, an
identity stream without an age recipient, an archive_timeout longer than the
recovery point objective.

Standard library only, Python 3.10: deploy/install-backups.sh and the restore
drill run it as root with the host's interpreter.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE / "backup"

DEFAULT_ENV = Path("/etc/ghsci-backup/backup.env")
DEFAULT_STATE_DIR = Path("/var/lib/ghsci-backup")
CREDSTORE = Path("/etc/credstore")
STANZA = "ghsci"
PGBACKREST_CONF = Path("/etc/ghsci-backup/pgbackrest.conf")
LITESTREAM_CONF = Path("/etc/ghsci-backup/litestream.yml")
RCLONE_CONF = Path("/etc/ghsci-backup/rclone.conf")
WRAPPER = Path("/usr/local/lib/ghsci/with-backup-credentials")

#: Pilot recovery point objective (22_PRODUCTION_READINESS.md §1).
RPO_SECONDS = 3600

#: Systemd credentials: name → what it is. ``restore`` ones are needed only to
#: read a backup back, never to write one.
CREDENTIALS = {
    "ghsci-backup-s3-key": ("S3 access key id", "write"),
    "ghsci-backup-s3-secret": ("S3 secret access key", "write"),
    "ghsci-backup-cipher-pass": ("pgBackRest passphrase", "write"),
    "ghsci-backup-grid-pass": ("rclone passphrase of the grid files", "write"),
    "ghsci-backup-age-identity": ("age private key for Litestream replicas", "restore"),
}

#: The identity databases, by file name under the data directory.
IDENTITY_DATABASES = ("auth.sqlite", "global.sqlite")

_BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_RULES: dict[str, tuple[str, str]] = {
    # key: (regex the value must match, what it is)
    "GHSCI_BACKUP_S3_ENDPOINT": (
        r"[A-Za-z0-9.-]+(:[0-9]{1,5})?",
        "host[:port], without https://",
    ),
    "GHSCI_BACKUP_S3_BUCKET": (
        r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]",
        "an S3 bucket name",
    ),
    "GHSCI_BACKUP_S3_REGION": (r"[a-z0-9-]{1,64}", "a region name"),
    "GHSCI_BACKUP_S3_PREFIX": (
        r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*",
        "a key prefix like ghsci/hpc4ai (no leading or trailing slash)",
    ),
    "GHSCI_BACKUP_S3_URI_STYLE": (r"host|path", "host or path"),
    "GHSCI_BACKUP_PG_VERSION": (
        r"1[5-9]|[2-9][0-9]",
        "a PostgreSQL major version (>= 15)",
    ),
    "GHSCI_BACKUP_PG_CLUSTER": (r"[A-Za-z0-9_-]+", "a Debian cluster name"),
    "GHSCI_BACKUP_PG_PORT": (r"[0-9]{1,5}", "a port"),
    "GHSCI_BACKUP_PG_DATA": (r"/[A-Za-z0-9._/-]+", "an absolute path"),
    "GHSCI_BACKUP_PG_DATABASE": (r"[a-z_][a-z0-9_]{0,62}", "a database name"),
    "GHSCI_BACKUP_PG_ARCHIVE_TIMEOUT_S": (r"[0-9]{1,5}", "seconds"),
    "GHSCI_BACKUP_PG_ARCHIVE_QUEUE_MAX": (
        r"[0-9]+(KiB|MiB|GiB|TiB)",
        "a size like 4GiB",
    ),
    "GHSCI_BACKUP_PROCESS_MAX": (r"[1-9][0-9]?", "a process count"),
    "GHSCI_BACKUP_IDENTITY_STREAM": (r"litestream|off", "litestream or off"),
    "GHSCI_BACKUP_DATA_DIR": (r"/[A-Za-z0-9._/-]+", "an absolute path"),
    "GHSCI_BACKUP_LITESTREAM_AGE_RECIPIENT": (
        rf"age1[{_BECH32}]{{58}}",
        "an age public key (age1..., from age-keygen)",
    ),
}
_REQUIRED = (
    "GHSCI_BACKUP_S3_ENDPOINT",
    "GHSCI_BACKUP_S3_BUCKET",
    "GHSCI_BACKUP_S3_REGION",
)
_DEFAULTS = {
    "GHSCI_BACKUP_S3_PREFIX": "ghsci",
    "GHSCI_BACKUP_S3_URI_STYLE": "host",
    "GHSCI_BACKUP_PG_VERSION": "17",
    "GHSCI_BACKUP_PG_CLUSTER": "main",
    "GHSCI_BACKUP_PG_PORT": "5433",
    "GHSCI_BACKUP_PG_DATABASE": "ghsci",
    "GHSCI_BACKUP_PG_ARCHIVE_TIMEOUT_S": "300",
    "GHSCI_BACKUP_PG_ARCHIVE_QUEUE_MAX": "4GiB",
    "GHSCI_BACKUP_PROCESS_MAX": "2",
    "GHSCI_BACKUP_IDENTITY_STREAM": "litestream",
    "GHSCI_BACKUP_DATA_DIR": "/mnt/work/ghsci/data",
}


class ConfigError(ValueError):
    """The settings file is missing, malformed, or would weaken a backup."""


@dataclass(frozen=True)
class BackupSettings:
    s3_endpoint: str
    s3_bucket: str
    s3_region: str
    s3_prefix: str
    s3_uri_style: str
    pg_version: str
    pg_cluster: str
    pg_port: int
    pg_data: str
    pg_database: str
    pg_archive_timeout_s: int
    pg_archive_queue_max: str
    process_max: int
    identity_stream: str
    data_dir: str
    age_recipient: str

    @property
    def pg_unit(self) -> str:
        return f"postgresql@{self.pg_version}-{self.pg_cluster}.service"

    @property
    def pg_bin_dir(self) -> str:
        return f"/usr/lib/postgresql/{self.pg_version}/bin"

    @property
    def litestream(self) -> bool:
        return self.identity_stream == "litestream"


def parse_env(text: str) -> dict[str, str]:
    """``KEY=VALUE`` lines; ``#`` comments; optional matching quotes.

    Parsed, never sourced: the file is read by root.
    """

    values: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key):
            raise ConfigError(f"line {number}: expected KEY=VALUE, got {raw!r}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values


def settings_from_mapping(raw: dict[str, str]) -> BackupSettings:
    values = dict(_DEFAULTS)
    values.update({k: v for k, v in raw.items() if k.startswith("GHSCI_BACKUP_")})
    unknown = sorted(
        k for k in raw if k.startswith("GHSCI_BACKUP_") and k not in _RULES
    )
    if unknown:
        raise ConfigError(f"unknown setting(s): {', '.join(unknown)}")
    missing = [k for k in _REQUIRED if not values.get(k)]
    if missing:
        raise ConfigError(f"required setting(s) missing: {', '.join(missing)}")
    if not values.get("GHSCI_BACKUP_PG_DATA"):
        values["GHSCI_BACKUP_PG_DATA"] = (
            f"/var/lib/postgresql/{values['GHSCI_BACKUP_PG_VERSION']}/"
            f"{values['GHSCI_BACKUP_PG_CLUSTER']}"
        )
    stream = values.get("GHSCI_BACKUP_IDENTITY_STREAM", "")
    for key, (pattern, meaning) in _RULES.items():
        value = values.get(key, "")
        if (
            key == "GHSCI_BACKUP_LITESTREAM_AGE_RECIPIENT"
            and stream == "off"
            and not value
        ):
            continue
        if "$" in value or "`" in value:
            raise ConfigError(f"{key}: no '$' or '`' allowed (Litestream expands them)")
        if not re.fullmatch(pattern, value):
            raise ConfigError(f"{key}={value!r} is not {meaning}")
    if ".." in values["GHSCI_BACKUP_S3_PREFIX"].split("/"):
        raise ConfigError("GHSCI_BACKUP_S3_PREFIX may not contain '..'")
    port = int(values["GHSCI_BACKUP_PG_PORT"])
    if not 0 < port < 65536:
        raise ConfigError(f"GHSCI_BACKUP_PG_PORT={port} is not a port")
    timeout = int(values["GHSCI_BACKUP_PG_ARCHIVE_TIMEOUT_S"])
    if not 60 <= timeout <= RPO_SECONDS:
        raise ConfigError(
            f"GHSCI_BACKUP_PG_ARCHIVE_TIMEOUT_S={timeout}: must be 60..{RPO_SECONDS} "
            "seconds — it bounds what a crash loses, and the objective is one hour"
        )
    return BackupSettings(
        s3_endpoint=values["GHSCI_BACKUP_S3_ENDPOINT"],
        s3_bucket=values["GHSCI_BACKUP_S3_BUCKET"],
        s3_region=values["GHSCI_BACKUP_S3_REGION"],
        s3_prefix=values["GHSCI_BACKUP_S3_PREFIX"],
        s3_uri_style=values["GHSCI_BACKUP_S3_URI_STYLE"],
        pg_version=values["GHSCI_BACKUP_PG_VERSION"],
        pg_cluster=values["GHSCI_BACKUP_PG_CLUSTER"],
        pg_port=port,
        pg_data=values["GHSCI_BACKUP_PG_DATA"].rstrip("/"),
        pg_database=values["GHSCI_BACKUP_PG_DATABASE"],
        pg_archive_timeout_s=timeout,
        pg_archive_queue_max=values["GHSCI_BACKUP_PG_ARCHIVE_QUEUE_MAX"],
        process_max=int(values["GHSCI_BACKUP_PROCESS_MAX"]),
        identity_stream=stream,
        data_dir=values["GHSCI_BACKUP_DATA_DIR"].rstrip("/"),
        age_recipient=values.get("GHSCI_BACKUP_LITESTREAM_AGE_RECIPIENT", ""),
    )


def load_settings(path: Path) -> BackupSettings:
    if not path.is_file():
        raise ConfigError(
            f"{path} does not exist: off-host backups are not configured "
            "(docs/DEPLOY.md, 'Off-host backups')"
        )
    return settings_from_mapping(parse_env(path.read_text(encoding="utf-8")))


# --- rendering -----------------------------------------------------------------


def _fill(template: str, values: dict[str, str]) -> str:
    text = template
    for key, value in values.items():
        text = text.replace(f"@{key}@", value)
    leftover = re.findall(r"@[A-Z][A-Z0-9_]*@", text)
    if leftover:
        raise ConfigError(
            f"template placeholders left unfilled: {sorted(set(leftover))}"
        )
    return text


def _values(s: BackupSettings) -> dict[str, str]:
    return {
        "S3_ENDPOINT": s.s3_endpoint,
        "S3_BUCKET": s.s3_bucket,
        "S3_REGION": s.s3_region,
        "S3_URI_STYLE": s.s3_uri_style,
        "S3_PREFIX": s.s3_prefix,
        "PROCESS_MAX": str(s.process_max),
        "PG_ARCHIVE_QUEUE_MAX": s.pg_archive_queue_max,
        "PG_ARCHIVE_TIMEOUT_S": str(s.pg_archive_timeout_s),
        "PG_DATA": s.pg_data,
        "PG_PORT": str(s.pg_port),
        "PG_VERSION": s.pg_version,
        "PG_CLUSTER": s.pg_cluster,
    }


def _template(name: str) -> str:
    return (TEMPLATES / name).read_text(encoding="utf-8")


def render_pgbackrest(s: BackupSettings) -> str:
    return _fill(_template("pgbackrest.conf.template"), _values(s))


def render_litestream(s: BackupSettings, *, restore: bool = False) -> str:
    """Replication config, or (``restore``) the same with the age identity.

    The identity is never written out: Litestream expands the
    ``LITESTREAM_AGE_IDENTITY`` variable that with-backup-credentials exports
    from the ``ghsci-backup-age-identity`` credential.
    """

    if not s.litestream:
        raise ConfigError(
            "GHSCI_BACKUP_IDENTITY_STREAM=off: there is no Litestream config"
        )
    blocks = []
    for name in IDENTITY_DATABASES:
        lines = [
            f"  - path: {s.data_dir}/{name}",
            "    replicas:",
            "      - type: s3",
            f"        bucket: {s.s3_bucket}",
            f"        path: {s.s3_prefix}/litestream/{name}",
            f"        endpoint: https://{s.s3_endpoint}",
            f"        region: {s.s3_region}",
            f"        force-path-style: {'true' if s.s3_uri_style == 'path' else 'false'}",
            # Each change reaches the store within ten seconds.
            "        sync-interval: 10s",
            # A fresh snapshot daily, and 14 days of snapshots and WAL kept:
            # the same two-week point-in-time window as the Postgres backups.
            "        snapshot-interval: 24h",
            "        retention: 336h",
            "        age:",
            "          recipients:",
            f"            - {s.age_recipient}",
        ]
        if restore:
            lines += [
                "          identities:",
                "            - ${LITESTREAM_AGE_IDENTITY}",
            ]
        blocks.append("\n".join(lines))
    return _fill(_template("litestream.yml.template"), {"DATABASES": "\n".join(blocks)})


def render_rclone(s: BackupSettings) -> str:
    return _fill(
        _template("rclone.conf.template"),
        {
            **_values(s),
            "DATA_DIR": s.data_dir,
            "S3_PATH_STYLE": "true" if s.s3_uri_style == "path" else "false",
        },
    )


def render_archive_conf(s: BackupSettings) -> str:
    return _fill(_template("postgresql-archive.conf.template"), _values(s))


def render_credentials_dropin(s: BackupSettings) -> str:
    return _fill(_template("postgresql-credentials.conf.template"), _values(s))


def rendered_files(s: BackupSettings) -> dict[Path, str]:
    """Every rendered file, by its absolute path on the host."""

    files = {
        PGBACKREST_CONF: render_pgbackrest(s),
        RCLONE_CONF: render_rclone(s),
        Path(
            f"/etc/postgresql/{s.pg_version}/{s.pg_cluster}/conf.d/ghsci-archive.conf"
        ): (render_archive_conf(s)),
        Path(f"/etc/systemd/system/{s.pg_unit}.d/ghsci-backup-credentials.conf"): (
            render_credentials_dropin(s)
        ),
    }
    if s.litestream:
        files[LITESTREAM_CONF] = render_litestream(s)
    return files


def write_files(files: dict[Path, str], root: Path) -> list[Path]:
    """Write each file under ``root``, atomically, 0644; return what changed."""

    changed = []
    for absolute, content in files.items():
        target = root / absolute.relative_to("/")
        if target.is_file() and target.read_text(encoding="utf-8") == content:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
            os.chmod(tmp, 0o644)
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        changed.append(absolute)
    return changed


def missing_credentials(directory: Path, *, purpose: str = "write") -> list[str]:
    wanted = [
        name
        for name, (_, use) in CREDENTIALS.items()
        if purpose == "restore" or use == "write"
    ]
    return [name for name in wanted if not is_file(directory / name)]


def is_file(path: Path) -> bool:
    """``Path.is_file``, except that a file in a directory this user may not
    look into (systemd's /etc/credstore, a release's venv) is not there for
    it: Python raises PermissionError rather than answering False."""
    try:
        return path.is_file()
    except PermissionError:
        return False


# --- status --------------------------------------------------------------------

#: What the watchdog alerts on, in seconds: (warn, page). One table, so the
#: shell watchdog, the docs and this report cannot drift apart: the watchdog
#: test reads these numbers out of this file.
THRESHOLDS = {
    "recovery_point": (RPO_SECONDS, 2 * RPO_SECONDS),
    "base_backup": (26 * 3600, 50 * 3600),
    "grid_files": (RPO_SECONDS, 2 * RPO_SECONDS),
    "identity_archive": (2 * 3600, 4 * 3600),
    "restore_drill": (30 * 86400, 45 * 86400),
}

#: The stamp files the backup units touch on success, under the state dir.
STAMPS = {
    "recovery_point": ("pg/archive-check.ok",),
    "base_backup": ("pg/backup-full.ok", "pg/backup-diff.ok", "pg/backup-incr.ok"),
    "grid_files": ("grid/copy.ok",),
    "restore_drill": ("drills/latest.json",),
}


def status(
    env: Path, state_dir: Path, *, now: float | None = None
) -> dict[str, object]:
    """Ages of the newest proof of each kind of backup, against thresholds."""

    now = time.time() if now is None else now
    if not env.is_file():
        return {"configured": False, "level": "warn", "checks": {}}
    checks: dict[str, dict[str, object]] = {}
    worst = "ok"
    for name, stamps in STAMPS.items():
        mtimes = [
            (state_dir / stamp).stat().st_mtime
            for stamp in stamps
            if (state_dir / stamp).is_file()
        ]
        warn, page = THRESHOLDS[name]
        age = None if not mtimes else max(0, int(now - max(mtimes)))
        if age is None:
            level = "warn" if name == "restore_drill" else "page"
        elif age > page:
            level = "page"
        elif age > warn:
            level = "warn"
        else:
            level = "ok"
        checks[name] = {"age_s": age, "warn_s": warn, "page_s": page, "level": level}
        if level == "page" or (level == "warn" and worst == "ok"):
            worst = level
    return {"configured": True, "level": worst, "checks": checks}


# --- CLI -----------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="backup_config.py")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "render", "status", "litestream-restore-config"):
        p = sub.add_parser(name)
        p.add_argument("--env", type=Path, default=DEFAULT_ENV)
        if name == "render":
            p.add_argument("--root", type=Path, default=Path("/"))
        if name == "status":
            p.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR)
    args = parser.parse_args(argv)

    if args.command == "status":
        sys.stdout.write(json.dumps(status(args.env, args.state_dir), indent=2) + "\n")
        return 0
    try:
        settings = load_settings(args.env)
        files = rendered_files(settings)
        if args.command == "litestream-restore-config":
            # To stdout: the identity is a $VARIABLE, so the text holds no secret.
            sys.stdout.write(render_litestream(settings, restore=True))
            return 0
    except ConfigError as exc:
        sys.stderr.write(f"FAIL: {args.env}: {exc}\n")
        return 1
    if args.command == "check":
        for path in files:
            sys.stdout.write(f"would render {path}\n")
        return 0
    for path in write_files(files, args.root):
        sys.stdout.write(f"rendered {path}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
