#!/usr/bin/env python3
"""The restore drill: the latest off-host backup, restored and proven to serve.

    sudo python3 /opt/ghsci/deploy/restore_drill.py plan    # dry run: prints every
                                                            # step, touches nothing
    sudo python3 /opt/ghsci/deploy/restore_drill.py run     # restore, prove, record

A backup is not evidence until it has been restored (22_PRODUCTION_READINESS.md
§3, invariant 10). ``run`` does it end to end, on the production host, without
touching production:

 1. ``pgbackrest info``: the newest backup in the repository.
 2. The anchor: production's current WAL position and time, then ``pgbackrest
    check``, which switches WAL and waits until that segment is off the box.
    The restore has to reach the anchor; that is the recovery point measured.
 3. ``pgbackrest restore`` into a scratch directory (all of WAL replayed,
    archiving OFF, every tablespace remapped into the scratch tree, only the
    GHSCI database restored usable), then a scratch postmaster on its own port
    and a private socket, never TCP.
 4. The identity databases from Litestream (or, if it is off, the newest local
    archive — which is on the same box and so is reported as a failure of the
    off-host check), verified with ``PRAGMA integrity_check``.
 5. The grid files the restored database names, from their copy in the store. One
    that is not there fails the drill, by name.
 6. A scratch API from the serving release against all of it, in ``disabled``
    auth mode with a scratch sentinel; ``/api/v1/ready`` must answer 200 and
    ``/api/v1/projects`` must list what the restored control plane holds.
 7. Everything scratch is stopped and removed, and the evidence — recovery
    point and recovery time against the 1 h / 4 h objectives, every check, every
    step's duration — is written to ``/var/lib/ghsci-backup/drills/`` as
    ``<stamp>.json`` and ``latest.json``. The watchdog alerts on its age.

Production is read and never written. The scratch postmaster runs with
``archive_mode=off`` on the command line (which beats anything restored in
postgresql.auto.conf), so it can never push WAL into the production repository.

Standard library only, Python 3.10: root runs it with the host's interpreter.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import pwd
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backup_config as bc  # noqa: E402 - beside this file, on any host

UTC_TZ = timezone.utc  # noqa: UP017 - the host python3 is 3.10 (no datetime.UTC)
MARKER = ".ghsci-restore-drill"
SCHEMA_VERSION = 1
_LSN = re.compile(r"^[0-9A-F]{1,8}/[0-9A-F]{1,8}$")
_SCHEMA = re.compile(r"^[a-z_][a-z0-9_]{0,48}$")
_SAFE_PATH = re.compile(r"^/[A-Za-z0-9._/-]+$")


class DrillError(RuntimeError):
    """A step failed; the message is what the evidence records."""


def iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, UTC_TZ).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- configuration -------------------------------------------------------------


def read_app_env(path: Path) -> dict[str, str]:
    """``GHSCI_*`` lines of the host .env. Lenient: it is not ours to validate."""

    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for raw in text.splitlines():
        match = re.match(r"^\s*(?:export\s+)?(GHSCI_[A-Z0-9_]+)=(.*)$", raw)
        if match:
            value = match.group(2).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[match.group(1)] = value
    return values


@dataclass(frozen=True)
class DrillConfig:
    backup: bc.BackupSettings
    scratch: Path
    scratch_port: int
    evidence_dir: Path
    release: Path
    app_env: Path
    credentials_dir: Path
    identity_archive: Path
    service_user: str = "ghsci"
    pg_user: str = "postgres"
    rpo_s: int = bc.RPO_SECONDS
    rto_s: int = 4 * 3600
    keep_scratch: bool = False

    @property
    def pgdata(self) -> Path:
        return self.scratch / "pgdata"

    @property
    def run_dir(self) -> Path:
        return self.scratch / "run"

    @property
    def logs(self) -> Path:
        return self.scratch / "logs"

    @property
    def api_dir(self) -> Path:
        return self.scratch / "api"

    @property
    def artifacts(self) -> Path:
        return self.api_dir / "data" / "artifacts"

    @property
    def grid_files(self) -> Path:
        """The list of the files ``restore-grid`` fetches."""
        return self.scratch / "grid-files"

    @property
    def tablespaces(self) -> Path:
        return self.scratch / "tablespaces"

    @property
    def schema(self) -> str:
        return read_app_env(self.app_env).get("GHSCI_STORAGE__SCHEMA_NAME") or "ghsci"

    def bin(self, name: str) -> str:
        return f"{self.backup.pg_bin_dir}/{name}"


def _within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def safety_problems(cfg: DrillConfig) -> list[str]:
    """What would make the drill dangerous. Any one of these refuses to run."""

    problems = []
    scratch = cfg.scratch
    live = Path(cfg.backup.pg_data)
    data = Path(cfg.backup.data_dir)
    if not _SAFE_PATH.match(str(scratch)) or len(scratch.parts) < 3:
        problems.append(
            f"scratch directory {scratch} must be an absolute path at least two "
            "levels deep, of letters, digits, '.', '_', '-' and '/'"
        )
    for name, other in (("the live data directory", live), ("GHSCI's data", data)):
        if _within(scratch, other) or _within(other, scratch):
            problems.append(f"scratch directory {scratch} overlaps {name} {other}")
    if _within(scratch, Path("/opt/ghsci")):
        problems.append(f"scratch directory {scratch} is inside /opt/ghsci")
    if cfg.scratch_port == cfg.backup.pg_port:
        problems.append(f"scratch port {cfg.scratch_port} is the production port")
    if not 1024 <= cfg.scratch_port <= 65535:
        problems.append(f"scratch port {cfg.scratch_port} is not 1024..65535")
    if not cfg.evidence_dir.is_absolute():
        problems.append(f"evidence directory {cfg.evidence_dir} is not absolute")
    if not _SCHEMA.match(cfg.schema):
        problems.append(
            f"GHSCI_STORAGE__SCHEMA_NAME {cfg.schema!r} is not a schema name"
        )
    return problems


def secret_env(cfg: DrillConfig) -> dict[str, str]:
    """The repository secrets, for the child processes' environment only."""

    def read(name: str) -> str:
        try:
            return (cfg.credentials_dir / name).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    env = {}
    pairs = {
        "ghsci-backup-s3-key": ("PGBACKREST_REPO1_S3_KEY", "LITESTREAM_ACCESS_KEY_ID"),
        "ghsci-backup-s3-secret": (
            "PGBACKREST_REPO1_S3_KEY_SECRET",
            "LITESTREAM_SECRET_ACCESS_KEY",
        ),
        "ghsci-backup-cipher-pass": ("PGBACKREST_REPO1_CIPHER_PASS",),
        "ghsci-backup-age-identity": ("LITESTREAM_AGE_IDENTITY",),
    }
    for name, variables in pairs.items():
        value = read(name)
        if value:
            for variable in variables:
                env[variable] = value
    return env


# --- the commands ----------------------------------------------------------------


def pgbackrest(*args: str) -> list[str]:
    return [
        "/usr/bin/pgbackrest",
        f"--config={bc.PGBACKREST_CONF}",
        f"--stanza={bc.STANZA}",
        *args,
    ]


ANCHOR_SQL = (
    "SELECT pg_current_wal_lsn(), extract(epoch FROM now())::bigint, "
    "(SELECT setting FROM pg_settings WHERE name = 'archive_timeout'), "
    "coalesce(extract(epoch FROM now() - a.last_archived_time)::bigint::text, ''), "
    "(a.last_failed_time IS NOT NULL AND (a.last_archived_time IS NULL "
    "OR a.last_failed_time > a.last_archived_time)) "
    "FROM pg_stat_archiver a"
)


def verify_sql(schema: str, anchor_lsn: str) -> str:
    if not _SCHEMA.match(schema) or not _LSN.match(anchor_lsn):
        raise DrillError(f"refusing to build SQL from {schema!r} / {anchor_lsn!r}")
    return (
        "SELECT pg_last_wal_replay_lsn(), "  # noqa: S608 - schema and LSN matched above
        "coalesce(extract(epoch FROM pg_last_xact_replay_timestamp())::bigint::text, ''), "
        f"coalesce((pg_wal_lsn_diff(pg_last_wal_replay_lsn(), '{anchor_lsn}') >= 0)::text, ''), "
        f"(SELECT count(*) FROM {schema}.projects), "
        f"(SELECT nspowner::regrole FROM pg_namespace WHERE nspname = '{schema}')"
    )


def _sha256(path: Path) -> str:
    """Stream large restored files on the host's Python 3.10."""
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def grid_digests_sql(schema: str) -> str:
    """``project|digest`` of every grid file a row names."""
    if not _SCHEMA.match(schema):
        raise DrillError(f"refusing to build SQL from {schema!r}")
    return (
        f"SELECT project_id, digest FROM {schema}_curated.grid_input UNION "  # noqa: S608 - schema matched above
        f"SELECT project_id, grid_layer_digest FROM {schema}_curated.indicator_result_set "
        "WHERE grid_layer_digest IS NOT NULL"
    )


def commands(cfg: DrillConfig, *, anchor_lsn: str = "0/0") -> dict[str, list[str]]:
    """Every command the drill runs, by step. The dry run prints exactly these."""

    s = cfg.backup
    psql_live = [
        cfg.bin("psql"),
        "-p",
        str(s.pg_port),
        "-d",
        s.pg_database,
        "-XAtq",
        "-F",
        "|",
        "-v",
        "ON_ERROR_STOP=1",
    ]
    psql_scratch = [
        cfg.bin("psql"),
        "-h",
        str(cfg.run_dir),
        "-p",
        str(cfg.scratch_port),
        "-d",
        s.pg_database,
        "-XAtq",
        "-F",
        "|",
        "-v",
        "ON_ERROR_STOP=1",
    ]
    # Command-line settings beat postgresql.auto.conf, which the restore brings
    # back from production and which may name production's port or archiving.
    postmaster_opts = " ".join(
        [
            f"-p {cfg.scratch_port}",
            "-c listen_addresses=",
            f"-c unix_socket_directories={cfg.run_dir}",
            "-c archive_mode=off",
            "-c hot_standby=off",
            "-c shared_buffers=512MB",
            "-c max_connections=40",
            "-c cluster_name=ghsci-restore-drill",
        ]
    )
    return {
        "repository-info": pgbackrest("--output=json", "info"),
        "anchor": [*psql_live, "-c", ANCHOR_SQL],
        "archive-check": pgbackrest("check"),
        "restore": pgbackrest(
            f"--pg1-path={cfg.pgdata}",
            "--type=default",
            "--archive-mode=off",
            f"--tablespace-map-all={cfg.tablespaces}",
            f"--db-include={s.pg_database}",
            "--log-level-console=info",
            "restore",
        ),
        "start-postgres": [
            cfg.bin("pg_ctl"),
            "-D",
            str(cfg.pgdata),
            "-l",
            str(cfg.logs / "postgres" / "postgres.log"),
            "-w",
            "-t",
            str(cfg.rto_s),
            "-o",
            postmaster_opts,
            "start",
        ],
        "promoted": [*psql_scratch, "-c", "SELECT pg_is_in_recovery()"],
        "verify-database": [*psql_scratch, "-c", verify_sql(cfg.schema, anchor_lsn)],
        "grid-digests": [*psql_scratch, "-c", grid_digests_sql(cfg.schema)],
        "restore-grid": [
            str(bc.WRAPPER),
            "--credentials-dir",
            str(cfg.credentials_dir),
            "--",
            "/usr/bin/rclone",
            f"--config={bc.RCLONE_CONF}",
            "copy",
            f"--files-from={cfg.grid_files}",
            "grid:",
            str(cfg.artifacts),
        ],
        "stop-postgres": [
            cfg.bin("pg_ctl"),
            "-D",
            str(cfg.pgdata),
            "-m",
            "fast",
            "-w",
            "stop",
        ],
    }


def scratch_postgresql_conf(cfg: DrillConfig) -> str:
    return "\n".join(
        [
            "# Written by deploy/restore_drill.py for a scratch restore. Never production.",
            f"port = {cfg.scratch_port}",
            "listen_addresses = ''",
            f"unix_socket_directories = '{cfg.run_dir}'",
            # The socket belongs to postgres's group, which the service user is
            # not in. The directory is what limits access: 0750 postgres:<the
            # service group>, so the socket itself is opened up within it.
            "unix_socket_permissions = 0777",
            "archive_mode = off",
            "hot_standby = off",
            "shared_buffers = 512MB",
            "max_connections = 40",
            "logging_collector = off",
            "",
        ]
    )


def scratch_pg_hba() -> str:
    # The socket directory is 0750 postgres:<service group>, so only postgres
    # and the service account can reach it; nothing listens on TCP.
    return "\n".join(
        [
            "# Written by deploy/restore_drill.py. Unix socket only.",
            "local all postgres peer",
            "local all all trust",
            "",
        ]
    )


def api_env(cfg: DrillConfig, *, role: str, port: int) -> dict[str, str]:
    """The scratch API's whole environment: release.sh's smoke test, plus the
    server edition pointed at the scratch cluster. Nothing from production's
    .env but the schema name, so no production secret reaches it."""

    api = cfg.api_dir
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(api),
        "GHSCI_EDITION": "server",
        "GHSCI_STORAGE__DSN": (
            f"postgresql://{urllib.parse.quote(role, safe='')}@/{cfg.backup.pg_database}"
            f"?host={cfg.run_dir}&port={cfg.scratch_port}"
        ),
        "GHSCI_STORAGE__SCHEMA_NAME": cfg.schema,
        "GHSCI_STORAGE__DATA_DIR": str(api / "data"),
        "GHSCI_STORAGE__UPLOADS_DIR": str(api / "data" / "uploads"),
        "GHSCI_CACHE__DIR": str(api / "cache"),
        "GHSCI_LINEAGE__FILE_PATH": str(api / "lineage"),
        "GHSCI_AUTH__MODE": "disabled",
        "GHSCI_AUTH__SENTINEL_PATH": str(api / ".auth-enforced"),
        "GHSCI_SERVER__SERVE_FRONTEND": "false",
        "GHSCI_SERVER__ENABLE_DOCS": "false",
    }
    # GHSCI_CODE_VERSION and the fonts directory, as systemd loads them.
    env.update(read_app_env(cfg.release / "release.env"))
    return env


def api_argv(cfg: DrillConfig, port: int) -> list[str]:
    return [
        str(cfg.release / "venv" / "bin" / "uvicorn"),
        "ghsci.api:create_app_from_deployment",
        "--factory",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]


def litestream_restore_argv(cfg: DrillConfig, name: str, output: Path) -> list[str]:
    return [
        "/usr/bin/litestream",
        "restore",
        "-config",
        str(cfg.scratch / "litestream-restore.yml"),
        "-o",
        str(output),
        f"{cfg.backup.data_dir}/{name}",
    ]


# --- running ---------------------------------------------------------------------


@dataclass
class Result:
    rc: int
    stdout: str
    stderr: str
    seconds: float


class Runner:
    """Runs commands for real, each as exactly one user. Tests replace it."""

    def __init__(self, logs: Path | None = None) -> None:
        self.logs = logs

    def _identity(self, user: str | None) -> dict[str, Any]:
        if user is None:
            return {}
        entry = pwd.getpwnam(user)
        return {"user": entry.pw_uid, "group": entry.pw_gid, "extra_groups": []}

    def run(
        self,
        name: str,
        argv: list[str],
        *,
        user: str | None,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> Result:
        started = time.monotonic()
        base = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
        try:
            proc = subprocess.run(  # noqa: S603 - argv lists, no shell
                argv,
                capture_output=True,
                text=True,
                timeout=timeout,
                env={**base, **(env or {})},
                cwd="/",
                **self._identity(user),
            )
            result = Result(
                proc.returncode, proc.stdout, proc.stderr, time.monotonic() - started
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            result = Result(-1, "", str(exc), time.monotonic() - started)
        if self.logs is not None and self.logs.is_dir():
            (self.logs / f"{name}.log").write_text(
                f"$ {' '.join(argv)}\n--- rc={result.rc}\n{result.stdout}\n--- stderr\n{result.stderr}",
                encoding="utf-8",
            )
        return result

    def spawn(
        self, name: str, argv: list[str], *, user: str, env: dict[str, str], log: Path
    ) -> subprocess.Popen[bytes]:
        handle = log.open("ab")
        return subprocess.Popen(  # noqa: S603
            argv,
            stdout=handle,
            stderr=subprocess.STDOUT,
            env=env,
            cwd="/",
            **self._identity(user),
        )

    def http_get(self, url: str, timeout: float = 10.0) -> tuple[int, str]:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError):
            return 0, ""

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def now(self) -> float:
        return time.time()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def sqlite_summary(path: Path) -> dict[str, Any]:
    """Integrity and size of an identity database, opened read-only.

    ``immutable=1`` as well as ``mode=ro``: this runs as root, and a plain
    read-only open of a WAL database may still create its ``-shm`` and
    ``-wal`` sidecars, root-owned. Beside the LIVE database that would lock
    the API out of its own identity store; beside the restored copy, out of
    the scratch one. Immutable opens create nothing and take no lock. On the
    live file they read only what has been checkpointed, which is fine for the
    user count reported here, and nothing else is read from it.
    """

    con = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        tables = [
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        ]
        users = None
        if "auth_user" in tables:
            users = con.execute("SELECT count(*) FROM auth_user").fetchone()[0]
        return {"integrity": integrity, "tables": len(tables), "users": users}
    finally:
        con.close()


def plane_project_count(path: Path) -> int | None:
    """The projects the restored control plane holds (it owns them) that
    ``/api/v1/projects`` lists, or ``None`` when it is missing.

    Opened ``mode=ro`` WITHOUT ``immutable=1``: immutable ignores the ``-wal``,
    so a restored plane whose recent rows are still there would undercount. This
    is the drill's own scratch copy, never the live file, and the caller counts
    only while the scratch API still has it open: then its ``-shm`` and ``-wal``
    exist, and this root open creates no root-owned sidecar.

    A project whose deletion is active is hidden from that listing, so it is
    not counted either, nor is one a snapshot is run again in; one whose deletion ended (``done``/``failed``) is. The
    stage rule is copied, not imported: the drill runs under the host
    ``python3``, which has no ``ghsci``; a unit test keeps the copy in step.
    """

    if not path.is_file():
        return None
    con = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)
    try:
        return int(
            con.execute(
                "SELECT count(*) FROM projects WHERE NOT EXISTS ("
                "SELECT 1 FROM project_deletion_operation d "
                "WHERE d.project_id = projects.id "
                "AND d.stage NOT IN ('done', 'failed')) "
                "AND rerun_of_project_id IS NULL"
            ).fetchone()[0]
        )
    except sqlite3.Error:
        return None
    finally:
        con.close()


@dataclass
class Evidence:
    started_at: float
    steps: list[dict[str, Any]] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


class Drill:
    def __init__(self, cfg: DrillConfig, runner: Runner) -> None:
        self.cfg = cfg
        self.runner = runner
        self.evidence = Evidence(started_at=runner.now())
        self._env = secret_env(cfg)
        self._api: Any = None
        self._postgres_started = False

    # Each step: run, record, fail loudly.
    def _step(
        self,
        name: str,
        argv: list[str],
        *,
        user: str | None,
        env: bool = False,
        timeout: float | None = None,
        check: bool = True,
    ) -> Result:
        result = self.runner.run(
            name, argv, user=user, env=self._env if env else None, timeout=timeout
        )
        self.evidence.steps.append(
            {"name": name, "rc": result.rc, "seconds": round(result.seconds, 1)}
        )
        if check and result.rc != 0:
            tail = (result.stderr or result.stdout).strip().splitlines()[-3:]
            raise DrillError(f"{name} failed (rc={result.rc}): {' | '.join(tail)}")
        return result

    def run(self) -> dict[str, Any]:
        cfg, data = self.cfg, self.evidence.data
        try:
            self._prepare_scratch()
            cmds = commands(cfg)
            info = json.loads(
                self._step(
                    "repository-info",
                    cmds["repository-info"],
                    user=cfg.pg_user,
                    env=True,
                    timeout=600,
                ).stdout
            )
            data["backup"] = newest_backup(info)
            self._check_space(data["backup"])

            anchor = self._step(
                "anchor", cmds["anchor"], user=cfg.pg_user, timeout=60
            ).stdout
            data["anchor"] = parse_anchor(anchor)
            self._step(
                "archive-check",
                cmds["archive-check"],
                user=cfg.pg_user,
                env=True,
                timeout=900,
            )

            restore_started = self.runner.now()
            self._step(
                "restore",
                cmds["restore"],
                user=cfg.pg_user,
                env=True,
                timeout=cfg.rto_s,
            )
            data["restore_s"] = self.runner.now() - restore_started
            self._write_scratch_config()

            recovery_started = self.runner.now()
            self._postgres_started = True
            self._step(
                "start-postgres",
                cmds["start-postgres"],
                user=cfg.pg_user,
                env=True,
                timeout=cfg.rto_s + 60,
            )
            self._wait_promoted(cmds["promoted"])
            data["recovery_s"] = self.runner.now() - recovery_started

            verify_cmd = commands(cfg, anchor_lsn=data["anchor"]["lsn"])[
                "verify-database"
            ]
            data["database"] = parse_verify(
                self._step(
                    "verify-database", verify_cmd, user=cfg.pg_user, timeout=120
                ).stdout
            )

            data["grid_files"] = self._restore_grid_files(cmds)
            data["identity"] = self._restore_identity()

            api_started = self.runner.now()
            data["api"] = self._prove_api(data["database"]["owner_role"])
            data["api_s"] = self.runner.now() - api_started
            data["ready_at"] = self.runner.now()
        except DrillError as exc:
            self.evidence.error = str(exc)
        except Exception as exc:  # noqa: BLE001 - the evidence must record ANY failure
            self.evidence.error = f"{type(exc).__name__}: {exc}"
        finally:
            self._teardown()
        return self.report()

    def _prepare_scratch(self) -> None:
        cfg = self.cfg
        if cfg.scratch.exists():
            if (cfg.pgdata / "postmaster.pid").exists():
                raise DrillError(
                    f"a scratch postmaster from an earlier drill may still run: "
                    f"{cfg.bin('pg_ctl')} -D {cfg.pgdata} stop, then remove {cfg.scratch}"
                )
            if any(cfg.scratch.iterdir()) and not (cfg.scratch / MARKER).exists():
                raise DrillError(
                    f"{cfg.scratch} exists, is not empty and is not a drill's"
                )
            shutil.rmtree(cfg.scratch)
        pg = pwd.getpwnam(cfg.pg_user)
        svc = pwd.getpwnam(cfg.service_user)
        cfg.scratch.mkdir(parents=True, mode=0o711)
        os.chmod(cfg.scratch, 0o711)  # noqa: S103 - the service user passes through
        (cfg.scratch / MARKER).write_text("scratch tree of deploy/restore_drill.py\n")
        for path, mode, uid, gid in (
            (cfg.pgdata, 0o700, pg.pw_uid, pg.pw_gid),
            (cfg.tablespaces, 0o700, pg.pw_uid, pg.pw_gid),
            (cfg.run_dir, 0o750, pg.pw_uid, svc.pw_gid),
            # The drill's own (root's); -1 leaves the owner as created.
            (cfg.logs, 0o755, -1, -1),
            # pg_ctl -l writes here as postgres.
            (cfg.logs / "postgres", 0o755, pg.pw_uid, pg.pw_gid),
            (cfg.api_dir, 0o750, svc.pw_uid, svc.pw_gid),
            (cfg.api_dir / "data", 0o750, svc.pw_uid, svc.pw_gid),
        ):
            path.mkdir(mode=mode, exist_ok=True)
            os.chown(path, uid, gid)
            os.chmod(path, mode)
        if isinstance(self.runner, Runner):
            self.runner.logs = cfg.logs

    def _check_space(self, backup: dict[str, Any]) -> None:
        need = int((backup.get("size_bytes") or 0) * 1.2)
        free = shutil.disk_usage(self.cfg.scratch).free
        self.evidence.data["scratch_free_bytes"] = free
        if need and free < need:
            raise DrillError(
                f"{self.cfg.scratch} has {free} bytes free; restoring the newest backup "
                f"({backup.get('size_bytes')} bytes) needs about {need}"
            )

    def _write_scratch_config(self) -> None:
        pg = pwd.getpwnam(self.cfg.pg_user)
        for name, content in (
            ("postgresql.conf", scratch_postgresql_conf(self.cfg)),
            ("pg_hba.conf", scratch_pg_hba()),
            ("pg_ident.conf", "# Written by deploy/restore_drill.py.\n"),
        ):
            path = self.cfg.pgdata / name
            path.write_text(content, encoding="utf-8")
            os.chown(path, pg.pw_uid, pg.pw_gid)
            os.chmod(path, 0o600)

    def _wait_promoted(self, argv: list[str]) -> None:
        deadline = self.runner.now() + self.cfg.rto_s
        while self.runner.now() < deadline:
            result = self.runner.run(
                "promoted", argv, user=self.cfg.pg_user, timeout=30
            )
            if result.rc == 0 and result.stdout.strip() == "f":
                self.evidence.steps.append(
                    {"name": "promoted", "rc": 0, "seconds": 0.0}
                )
                return
            self.runner.sleep(5)
        raise DrillError("the scratch cluster did not finish recovery within the RTO")

    def _restore_grid_files(self, cmds: dict[str, list[str]]) -> dict[str, Any]:
        named = self._step(
            "grid-digests", cmds["grid-digests"], user=self.cfg.pg_user, timeout=120
        ).stdout.split()
        # Only these: the store keeps every file ever made. One it lacks is skipped
        # without an error, and told below.
        files = {
            f"{project}/grid/{digest}.tif": f"{project}/{digest}"
            for project, digest in (row.split("|") for row in named)
        }
        live = Path(self.cfg.backup.data_dir) / "artifacts"
        # A file younger than the recovery point objective may not be copied yet.
        fresh = self.evidence.started_at - self.cfg.rpo_s
        # The database does not name what a saved snapshot holds: its own file does. A
        # kept file can be older than its snapshot, whose age is the one that counts.
        saved = [
            path
            for path in live.glob("city_snapshots/*/[0-9a-f]*.json")
            if path.stat().st_mtime < fresh
        ]
        expected: dict[str, str] = {}
        for path in saved:
            folder = path.parent.relative_to(live)
            manifest = path.read_bytes()
            expected[f"{folder}/{path.name}"] = hashlib.sha256(manifest).hexdigest()
            for item in json.loads(manifest)["files"]:
                digest = item["sha256"]
                if not re.fullmatch(r"[0-9a-f]{64}", digest):
                    raise DrillError(f"invalid snapshot digest in {path.name}")
                expected[f"{folder}/sha256/{digest}"] = digest
        files.update((name, name) for name in expected)
        self.cfg.grid_files.write_text(
            "".join(f"{file}\n" for file in files), encoding="utf-8"
        )
        # As root, who alone can read the credentials here.
        self._step(
            "restore-grid", cmds["restore-grid"], user=None, timeout=self.cfg.rto_s
        )
        lost = []
        corrupt = []
        for file, name in files.items():
            restored = self.cfg.artifacts / file
            if restored.is_file():
                if file in expected and _sha256(restored) != expected[file]:
                    corrupt.append(name)
                continue
            if (
                file in expected
                or not (live / file).is_file()
                or (live / file).stat().st_mtime < fresh
            ):
                lost.append(name)
        return {"named": len(files), "lost": sorted(lost), "corrupt": sorted(corrupt)}

    def _restore_identity(self) -> dict[str, Any]:
        cfg = self.cfg
        out_dir = cfg.api_dir / "data"
        svc = pwd.getpwnam(cfg.service_user)
        source = "litestream" if cfg.backup.litestream else "local_archive"
        found: dict[str, Any] = {}
        if source == "litestream":
            conf = cfg.scratch / "litestream-restore.yml"
            conf.write_text(
                bc.render_litestream(cfg.backup, restore=True), encoding="utf-8"
            )
            # Owner stays the drill's (root); the service group may read it.
            os.chown(conf, -1, svc.pw_gid)
            os.chmod(conf, 0o640)
        for name in bc.IDENTITY_DATABASES:
            live = Path(cfg.backup.data_dir) / name
            if not live.is_file():
                found[name] = {"restored": False, "detail": "not present on this host"}
                continue
            output = out_dir / name
            if source == "litestream":
                self._step(
                    f"litestream-{name}",
                    litestream_restore_argv(cfg, name, output),
                    user=cfg.service_user,
                    env=True,
                    timeout=1800,
                )
            else:
                generations = sorted(
                    cfg.identity_archive.glob(f"{name}.[0-9]*T[0-9]*Z")
                )
                if not generations:
                    found[name] = {
                        "restored": False,
                        "detail": "no local archive generation",
                    }
                    continue
                shutil.copyfile(generations[-1], output)
                os.chown(output, svc.pw_uid, svc.pw_gid)
            summary = sqlite_summary(output)
            summary["restored"] = summary["integrity"] == "ok"
            try:
                summary["live_users"] = sqlite_summary(live)["users"]
            except sqlite3.Error:
                summary["live_users"] = None
            found[name] = summary
        return {"source": source, "databases": found}

    def _prove_api(self, role: str) -> dict[str, Any]:
        cfg = self.cfg
        port = free_port()
        self._api = self.runner.spawn(
            "api",
            api_argv(cfg, port),
            user=cfg.service_user,
            env=api_env(cfg, role=role, port=port),
            log=cfg.logs / "api.log",
        )
        base = f"http://127.0.0.1:{port}"
        deadline = self.runner.now() + 900
        while self.runner.now() < deadline:
            status, _ = self.runner.http_get(f"{base}/api/v1/health")
            if status == 200:
                break
            if self._api.poll() is not None:
                raise DrillError(
                    f"the scratch API exited ({self._api.returncode}); see {cfg.logs}/api.log"
                )
            self.runner.sleep(2)
        else:
            raise DrillError(
                "the scratch API did not answer /api/v1/health within 15 minutes"
            )
        ready_status, ready_body = 0, ""
        for _ in range(30):
            ready_status, ready_body = self.runner.http_get(f"{base}/api/v1/ready")
            if ready_status == 200:
                break
            self.runner.sleep(2)
        projects_status, projects_body = self.runner.http_get(
            f"{base}/api/v1/projects", timeout=60
        )
        listed = None
        if projects_status == 200:
            try:
                listed = len(json.loads(projects_body))
            except ValueError:
                listed = None
        # Only while the API holds the file: see plane_project_count.
        counted = (
            plane_project_count(cfg.api_dir / "data" / "global.sqlite")
            if self._api.poll() is None
            else None
        )
        return {
            "ready_status": ready_status,
            "ready": _json_field(ready_body, "status"),
            "projects_status": projects_status,
            "projects_listed": listed,
            "projects_counted": counted,
        }

    def _teardown(self) -> None:
        cfg = self.cfg
        if self._api is not None and self._api.poll() is None:
            self._api.terminate()
            try:
                self._api.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self._api.kill()
        if self._postgres_started:
            stop = self.runner.run(
                "stop-postgres",
                commands(cfg)["stop-postgres"],
                user=cfg.pg_user,
                timeout=300,
            )
            if stop.rc != 0:
                self.runner.run(
                    "stop-postgres-immediate",
                    [
                        cfg.bin("pg_ctl"),
                        "-D",
                        str(cfg.pgdata),
                        "-m",
                        "immediate",
                        "-w",
                        "stop",
                    ],
                    user=cfg.pg_user,
                    timeout=120,
                )
        if not cfg.keep_scratch and (cfg.scratch / MARKER).exists():
            if cfg.logs.is_dir():
                kept = cfg.evidence_dir / "last-logs"
                shutil.rmtree(kept, ignore_errors=True)
                shutil.copytree(cfg.logs, kept)
            shutil.rmtree(cfg.scratch, ignore_errors=True)

    def report(self) -> dict[str, Any]:
        return assemble(self.cfg, self.evidence, finished_at=self.runner.now())


def _json_field(body: str, key: str) -> Any:
    try:
        value = json.loads(body)
    except ValueError:
        return None
    return value.get(key) if isinstance(value, dict) else None


# --- parsing and judging (pure; tested directly) -----------------------------------


def newest_backup(info: Any) -> dict[str, Any]:
    """The newest backup of the ghsci stanza from ``pgbackrest info --output=json``."""

    stanzas = (
        [s for s in info if s.get("name") == bc.STANZA]
        if isinstance(info, list)
        else []
    )
    if not stanzas:
        raise DrillError(f"the repository has no stanza {bc.STANZA!r}")
    backups = stanzas[0].get("backup") or []
    if not backups:
        raise DrillError(
            "the repository holds no backup yet: run ghsci-pg-backup-full first"
        )
    newest = max(backups, key=lambda b: b.get("timestamp", {}).get("stop", 0))
    info_block = newest.get("info", {})
    return {
        "label": newest.get("label"),
        "type": newest.get("type"),
        "stopped_at": iso(newest.get("timestamp", {}).get("stop")),
        "size_bytes": info_block.get("size"),
        "repository_bytes": (info_block.get("repository") or {}).get("size"),
    }


def parse_anchor(stdout: str) -> dict[str, Any]:
    fields = stdout.strip().split("|")
    if len(fields) != 5 or not _LSN.match(fields[0]):
        raise DrillError(f"unexpected anchor row: {stdout.strip()!r}")
    lsn, at, timeout, archived_age, failing = fields
    return {
        "lsn": lsn,
        "at": int(at),
        "archive_timeout_s": int(timeout),
        "last_archived_age_s": int(archived_age) if archived_age else None,
        "archiver_failing": failing == "t",
    }


def parse_verify(stdout: str) -> dict[str, Any]:
    fields = stdout.strip().split("|")
    if len(fields) != 5:
        raise DrillError(f"unexpected verification row: {stdout.strip()!r}")
    lsn, replayed_at, reached, projects, owner = fields
    return {
        "restored_lsn": lsn or None,
        "last_replayed_xact_at": int(replayed_at) if replayed_at else None,
        "reached_anchor": reached == "t",
        "projects": int(projects),
        "owner_role": owner.strip('"'),
    }


def assemble(
    cfg: DrillConfig, evidence: Evidence, *, finished_at: float
) -> dict[str, Any]:
    """The evidence document, with every check judged against the objectives."""

    d = evidence.data
    anchor = d.get("anchor") or {}
    database = d.get("database") or {}
    api = d.get("api") or {}
    identity = d.get("identity") or {}
    grid_files = d.get("grid_files") or {}
    ready_at = d.get("ready_at")
    rto_s = None if ready_at is None else round(ready_at - evidence.started_at, 1)
    healthy = anchor and not anchor.get("archiver_failing")
    exposure = anchor.get("archive_timeout_s") if healthy else None
    members = identity.get("databases") or {}
    present = {
        k: v
        for k, v in members.items()
        if v.get("detail") != "not present on this host"
    }

    def check(ok: Any, detail: str) -> dict[str, Any]:
        return {"ok": bool(ok), "detail": detail}

    checks = {
        "restored": check(
            d.get("restore_s") is not None, "pgbackrest restore completed"
        ),
        "reached_anchor": check(
            database.get("reached_anchor"),
            f"replay reached the anchor {anchor.get('lsn')} taken at drill start "
            f"(restored to {database.get('restored_lsn')})",
        ),
        "archiver_healthy": check(
            healthy, "pg_stat_archiver: no failure newer than the last success"
        ),
        "rpo_within_objective": check(
            exposure is not None and exposure <= cfg.rpo_s,
            f"a crash loses at most archive_timeout={exposure}s of writes "
            f"(objective {cfg.rpo_s}s)",
        ),
        "rto_within_objective": check(
            rto_s is not None and rto_s <= cfg.rto_s,
            f"backup to a ready API in {rto_s}s (objective {cfg.rto_s}s)",
        ),
        "api_ready": check(
            api.get("ready_status") == 200 and api.get("ready") == "ready",
            f"/api/v1/ready answered {api.get('ready_status')} {api.get('ready')!r}",
        ),
        "sample_query": check(
            api.get("projects_status") == 200
            and api.get("projects_listed") is not None
            and api.get("projects_listed") == api.get("projects_counted"),
            f"/api/v1/projects listed {api.get('projects_listed')}, the control "
            f"plane holds {api.get('projects_counted')}",
        ),
        "grid_files_restored": check(
            grid_files.get("lost") == [] and not grid_files.get("corrupt"),
            f"{grid_files.get('named')} grid files named by the database or a saved snapshot, "
            f"not in the store: {', '.join(grid_files.get('lost') or []) or 'none'}, "
            f"corrupt: {', '.join(grid_files.get('corrupt') or []) or 'none'}",
        ),
        "identity_restored": check(
            bool(present) and all(v.get("restored") for v in present.values()),
            ", ".join(
                f"{k}: {v.get('integrity', v.get('detail'))}"
                for k, v in members.items()
            )
            or "no identity database restored",
        ),
        "identity_off_host": check(
            identity.get("source") == "litestream",
            f"identity restored from {identity.get('source')}",
        ),
    }
    status = (
        "pass"
        if evidence.error is None and all(c["ok"] for c in checks.values())
        else "fail"
    )
    return {
        "schema": SCHEMA_VERSION,
        "status": status,
        "error": evidence.error,
        "started_at": iso(evidence.started_at),
        "finished_at": iso(finished_at),
        "host": socket.gethostname(),
        "release": read_app_env(cfg.release / "release.env").get("GHSCI_CODE_VERSION"),
        "backup": d.get("backup"),
        "rpo": {
            "objective_s": cfg.rpo_s,
            "anchor_at": iso(anchor.get("at")),
            "anchor_lsn": anchor.get("lsn"),
            "restored_lsn": database.get("restored_lsn"),
            "reached_anchor": database.get("reached_anchor"),
            "last_replayed_xact_at": iso(database.get("last_replayed_xact_at")),
            "archive_timeout_s": anchor.get("archive_timeout_s"),
            "last_archived_age_s": anchor.get("last_archived_age_s"),
            "exposure_bound_s": exposure,
        },
        "rto": {
            "objective_s": cfg.rto_s,
            "seconds": rto_s,
            "restore_s": _round(d.get("restore_s")),
            "recovery_s": _round(d.get("recovery_s")),
            "api_s": _round(d.get("api_s")),
        },
        "database": database or None,
        "api": api or None,
        "identity": identity or None,
        "grid_files": grid_files or None,
        "checks": checks,
        "steps": evidence.steps,
    }


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def write_evidence(directory: Path, document: dict[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC_TZ).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"{stamp}.json"
    body = json.dumps(document, indent=2, sort_keys=True) + "\n"
    path.write_text(body, encoding="utf-8")
    os.chmod(path, 0o644)
    latest = directory / ".latest.json.tmp"
    latest.write_text(body, encoding="utf-8")
    os.chmod(latest, 0o644)
    os.replace(latest, directory / "latest.json")
    return path


# --- the plan (dry run) -------------------------------------------------------------


def preconditions(cfg: DrillConfig) -> list[dict[str, Any]]:
    """Host state the run needs. Reported by the dry run, enforced by the run."""

    def item(name: str, ok: bool, detail: str) -> dict[str, Any]:
        return {"name": name, "ok": ok, "detail": detail}

    def user(name: str) -> bool:
        try:
            pwd.getpwnam(name)
        except KeyError:
            return False
        return True

    missing = bc.missing_credentials(cfg.credentials_dir, purpose="restore")
    if not cfg.backup.litestream:
        missing = [m for m in missing if m != "ghsci-backup-age-identity"]
    checks = [
        item(
            "root", os.geteuid() == 0, "the run drops to postgres and the service user"
        ),
        item(
            "credentials",
            not missing,
            f"in {cfg.credentials_dir}" + (f"; missing {missing}" if missing else ""),
        ),
        item(
            "pgbackrest",
            bc.is_file(Path("/usr/bin/pgbackrest")),
            "/usr/bin/pgbackrest",
        ),
        item("rclone", bc.is_file(Path("/usr/bin/rclone")), "/usr/bin/rclone"),
        item("pg_ctl", bc.is_file(Path(cfg.bin("pg_ctl"))), cfg.bin("pg_ctl")),
        item(
            "release",
            # Root's to read: the venv a release builds is not every user's.
            bc.is_file(cfg.release / "venv" / "bin" / "uvicorn"),
            f"{cfg.release}/venv/bin/uvicorn",
        ),
        item(
            "users",
            user(cfg.pg_user) and user(cfg.service_user),
            f"{cfg.pg_user}, {cfg.service_user}",
        ),
        item(
            "scratch",
            _scratch_is_reusable(cfg.scratch),
            f"{cfg.scratch} absent, empty, or an earlier drill's",
        ),
    ]
    if cfg.backup.litestream:
        checks.append(
            item(
                "litestream",
                bc.is_file(Path("/usr/bin/litestream")),
                "/usr/bin/litestream",
            )
        )
    return checks


def _scratch_is_reusable(scratch: Path) -> bool:
    """Absent, empty, or an earlier drill's. A kept scratch tree is root's
    (0700): a dry run by anyone else cannot look inside, so it cannot say."""
    try:
        return (
            not scratch.exists()
            or (scratch / MARKER).exists()
            or not any(scratch.iterdir())
        )
    except PermissionError:
        return False


def plan(cfg: DrillConfig) -> dict[str, Any]:
    cmds = commands(cfg, anchor_lsn="0/0")
    as_user = {
        "repository-info": cfg.pg_user,
        "anchor": cfg.pg_user,
        "archive-check": cfg.pg_user,
        "restore": cfg.pg_user,
        "start-postgres": cfg.pg_user,
        "promoted": cfg.pg_user,
        "verify-database": cfg.pg_user,
        "grid-digests": cfg.pg_user,
        "restore-grid": "root",
        "stop-postgres": cfg.pg_user,
    }
    steps = [{"name": k, "as": as_user[k], "command": v} for k, v in cmds.items()]
    if cfg.backup.litestream:
        for name in bc.IDENTITY_DATABASES:
            steps.append(
                {
                    "name": f"litestream-{name}",
                    "as": cfg.service_user,
                    "command": litestream_restore_argv(
                        cfg, name, cfg.api_dir / "data" / name
                    ),
                }
            )
    steps.append({"name": "api", "as": cfg.service_user, "command": api_argv(cfg, 0)})
    return {
        "mode": "dry-run",
        "scratch": str(cfg.scratch),
        "scratch_port": cfg.scratch_port,
        "live_pgdata": cfg.backup.pg_data,
        "database": cfg.backup.pg_database,
        "schema": cfg.schema,
        "identity_source": "litestream" if cfg.backup.litestream else "local_archive",
        "objectives": {"rpo_s": cfg.rpo_s, "rto_s": cfg.rto_s},
        "evidence": str(cfg.evidence_dir / "latest.json"),
        "postgresql_conf": scratch_postgresql_conf(cfg),
        "api_environment": sorted(api_env(cfg, role="<schema owner>", port=0)),
        "safety": safety_problems(cfg),
        "preconditions": preconditions(cfg),
        "steps": steps,
    }


# --- CLI ------------------------------------------------------------------------------


def config_from_args(args: argparse.Namespace) -> DrillConfig:
    settings = bc.load_settings(args.backup_env)
    credentials = Path(os.environ.get("CREDENTIALS_DIRECTORY") or args.credentials_dir)
    return DrillConfig(
        backup=settings,
        scratch=Path(args.scratch_dir),
        scratch_port=args.scratch_port or settings.pg_port + 100,
        evidence_dir=Path(args.evidence_dir),
        release=Path(os.path.realpath(args.release)),
        app_env=Path(args.app_env),
        credentials_dir=credentials,
        identity_archive=Path(args.identity_archive),
        rpo_s=args.rpo_seconds,
        rto_s=args.rto_seconds,
        keep_scratch=args.keep_scratch,
    )


def main(
    argv: list[str] | None = None, *, runner_factory: Callable[[], Runner] = Runner
) -> int:
    parser = argparse.ArgumentParser(
        prog="restore_drill.py", description="End-to-end restore drill."
    )
    parser.add_argument("command", choices=("plan", "run"))
    parser.add_argument("--dry-run", action="store_true", help="same as `plan`")
    parser.add_argument("--backup-env", type=Path, default=bc.DEFAULT_ENV)
    parser.add_argument(
        "--scratch-dir",
        default=os.environ.get(
            "GHSCI_DRILL_SCRATCH_DIR", "/mnt/work/ghsci-restore-drill"
        ),
    )
    parser.add_argument(
        "--scratch-port", type=int, default=0, help="default: production port + 100"
    )
    parser.add_argument("--evidence-dir", default=str(bc.DEFAULT_STATE_DIR / "drills"))
    parser.add_argument("--release", default="/opt/ghsci/current")
    parser.add_argument("--app-env", default="/opt/ghsci/.env")
    parser.add_argument("--credentials-dir", default=str(bc.CREDSTORE))
    parser.add_argument(
        "--identity-archive",
        default=os.environ.get("GHSCI_BACKUP_DIR", "/opt/ghsci/backups/auth"),
    )
    parser.add_argument("--rpo-seconds", type=int, default=bc.RPO_SECONDS)
    parser.add_argument("--rto-seconds", type=int, default=4 * 3600)
    parser.add_argument("--keep-scratch", action="store_true")
    args = parser.parse_args(argv)

    try:
        cfg = config_from_args(args)
    except bc.ConfigError as exc:
        sys.stderr.write(f"FAIL: {exc}\n")
        return 2
    problems = safety_problems(cfg)
    if args.command == "plan" or args.dry_run:
        sys.stdout.write(json.dumps(plan(cfg), indent=2) + "\n")
        return 1 if problems else 0
    if problems:
        for problem in problems:
            sys.stderr.write(f"FAIL: {problem}\n")
        return 1
    unmet = [p for p in preconditions(cfg) if not p["ok"]]
    if unmet:
        for p in unmet:
            sys.stderr.write(f"FAIL: {p['name']}: {p['detail']}\n")
        return 1
    lock_path = Path("/run/ghsci-restore-drill.lock")
    with lock_path.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            sys.stderr.write("FAIL: another restore drill is running\n")
            return 1
        document = Drill(cfg, runner_factory()).run()
    path = write_evidence(cfg.evidence_dir, document)
    sys.stdout.write(
        json.dumps(
            {
                "status": document["status"],
                "evidence": str(path),
                "checks": {k: v["ok"] for k, v in document["checks"].items()},
                "error": document["error"],
            },
            indent=2,
        )
        + "\n"
    )
    return 0 if document["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
