"""Tier 2 — a release with new migrations does not ship without its way back.

Migrations apply forward when the new API starts and nothing reverses them, so
the state just before they run is the one a bad release needs back.
``deploy/pre-switch-snapshot.sh`` takes it, after the drain and before anything
stops. The script runs for real against scratch release trees, with the host
commands (``sudo``, ``systemctl``, ``psql``, ``logger``) stubbed; the last test
runs ``switch.sh`` itself to prove a failed snapshot never stops the API.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.test_switch_rolls_back import _DARWIN_MV, _STUBS, _darwin_gnu
from tests.unit.test_switch_rolls_back import _release as _switch_release

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(shutil.which("bash") is None, reason="bash required"),
]

_DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
_SNAPSHOT = _DEPLOY / "pre-switch-snapshot.sh"
_PG = "src/ghsci_server/storage_postgres/migrations"
_AUTH = "src/ghsci/migrations/v1/auth"

_HOST_STUBS = {
    # sudo -n [-u user] cmd... -> cmd...
    "sudo": (
        "#!/usr/bin/env bash\n"
        'while [ $# -gt 0 ]; do case "$1" in -n) shift ;; -u) shift 2 ;; *) break ;; esac; done\n'
        'exec "$@"\n'
    ),
    "systemctl": (
        "#!/usr/bin/env bash\n"
        'printf "systemctl %s\\n" "$*" >> "$LOG"\n'
        'if [ "$*" = "start ghsci-pg-backup-incr.service" ]; then\n'
        '  [ "${INCR_RC:-0}" = 0 ] || exit "$INCR_RC"\n'
        '  if [ "${INCR_RUNS:-1}" = 1 ]; then mkdir -p "$STATE/pg" && touch "$STATE/pg/backup-incr.ok"; fi\n'
        "fi\n"
        "exit 0\n"
    ),
    "psql": (
        "#!/usr/bin/env bash\n"
        'printf "psql %s\\n" "$*" >> "$LOG"\n'
        'case "$*" in *pg_create_restore_point*) echo "1A/2B3C4D5E" ;; esac\n'
    ),
    "logger": '#!/usr/bin/env bash\nprintf "logger %s\\n" "$*" >> "$LOG"\n',
}


def _stubs(directory: Path, stubs: dict[str, str]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name, body in stubs.items():
        (directory / name).write_text(body)
        (directory / name).chmod(0o755)
    return directory


def _tree(release: Path, files: dict[str, str]) -> Path:
    for relative, sql in files.items():
        path = release / "source" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sql)
    return release


class Host:
    def __init__(self, tmp: Path, *, configured: bool) -> None:
        self.tmp = tmp
        self.log = tmp / "host.log"
        self.log.write_text("")
        self.state = tmp / "state"
        self.bin = _stubs(tmp / "bin", _HOST_STUBS)
        _darwin_gnu(self.bin)
        self.env_file = tmp / "backup.env"
        if configured:
            self.env_file.write_text("GHSCI_BACKUP_PG_PORT=5433\n")
        self.live = _tree(
            tmp / "live", {f"{_PG}/0001_a.sql": "CREATE TABLE a (x int);"}
        )

    def candidate(self, extra: dict[str, str]) -> Path:
        return _tree(
            self.tmp / "candidate",
            {f"{_PG}/0001_a.sql": "CREATE TABLE a (x int);", **extra},
        )

    def run(self, candidate: Path, **env: str) -> tuple[int, str]:
        proc = subprocess.run(
            ["bash", str(_SNAPSHOT), str(candidate), str(self.live)],
            capture_output=True,
            text=True,
            timeout=60,
            env={
                **os.environ,
                "PATH": f"{self.bin}:{os.environ['PATH']}",
                "LOG": str(self.log),
                "STATE": str(self.state),
                "GHSCI_BACKUP_ENV": str(self.env_file),
                "GHSCI_BACKUP_STATE_DIR": str(self.state),
                **env,
            },
        )
        return proc.returncode, proc.stdout + proc.stderr

    def host(self) -> str:
        return self.log.read_text()


def test_nothing_new_means_no_snapshot(tmp_path: Path) -> None:
    host = Host(tmp_path, configured=True)
    rc, out = host.run(host.candidate({}))
    assert rc == 0, out
    assert "no pre-switch snapshot needed" in out
    assert host.host() == ""


def test_new_postgres_migrations_get_a_backup_and_a_restore_point(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path, configured=True)
    candidate = host.candidate({f"{_PG}/0002_b.sql": "ALTER TABLE a ADD COLUMN y int;"})
    rc, out = host.run(candidate)
    assert rc == 0, out
    calls = host.host()
    assert "systemctl start ghsci-pg-backup-incr.service" in calls
    assert "pg_create_restore_point('ghsci-pre-candidate')" in calls
    assert calls.index("ghsci-pg-backup-incr") < calls.index("pg_create_restore_point")
    record = json.loads((host.state / "pre-switch" / "candidate.json").read_text())
    assert record["restore_point"] == "ghsci-pre-candidate"
    assert record["lsn"] == "1A/2B3C4D5E"
    assert record["new_migrations"] == ["postgres/0002_b.sql"]


def test_a_failed_backup_fails_the_switch(tmp_path: Path) -> None:
    host = Host(tmp_path, configured=True)
    candidate = host.candidate({f"{_PG}/0002_b.sql": "SELECT 1;"})
    rc, out = host.run(candidate, INCR_RC="1")
    assert rc != 0
    assert "pre-switch backup failed" in out
    assert "pg_create_restore_point" not in host.host()


def test_a_backup_unit_that_was_skipped_is_not_a_backup(tmp_path: Path) -> None:
    """`systemctl start` succeeds when a Condition skips the unit; only the
    stamp it writes after a real backup counts."""
    host = Host(tmp_path, configured=True)
    candidate = host.candidate({f"{_PG}/0002_b.sql": "SELECT 1;"})
    rc, out = host.run(candidate, INCR_RUNS="0")
    assert rc != 0
    assert "did not run" in out


def test_unconfigured_backups_warn_loudly_and_do_not_stop_the_deploy(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path, configured=False)
    candidate = host.candidate({f"{_PG}/0002_b.sql": "SELECT 1;"})
    rc, out = host.run(candidate)
    assert rc == 0, out
    assert "off-host backups are NOT configured" in out
    assert "logger -t ghsci-switch -p daemon.warning" in host.host()
    assert "ghsci-pg-backup-incr" not in host.host()


def test_the_override_is_explicit_and_loud(tmp_path: Path) -> None:
    host = Host(tmp_path, configured=True)
    candidate = host.candidate({f"{_PG}/0002_b.sql": "SELECT 1;"})
    rc, out = host.run(candidate, GHSCI_PRE_SWITCH_SNAPSHOT="skip")
    assert rc == 0
    assert "WITHOUT a pre-switch snapshot" in out
    assert "ghsci-pg-backup-incr" not in host.host()
    rc, out = host.run(candidate, GHSCI_PRE_SWITCH_SNAPSHOT="maybe")
    assert rc != 0


def test_new_identity_migrations_take_the_local_identity_snapshot(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path, configured=False)
    candidate = host.candidate({f"{_AUTH}/0099_x.sql": "ALTER TABLE u ADD COLUMN z;"})
    rc, out = host.run(candidate)
    assert rc == 0, out
    assert "systemctl start ghsci-auth-backup.service" in host.host()
    assert "no new Postgres migrations" in out


def test_switch_stops_before_the_api_when_the_snapshot_fails(tmp_path: Path) -> None:
    """End to end through switch.sh: the serving release is never stopped."""
    app = tmp_path / "app"
    old = _switch_release(app, "old", "server_tokens off; # old\n")
    new = _switch_release(app, "new", "server_tokens off; # new\n")
    _tree(old, {f"{_PG}/0001_a.sql": "SELECT 1;"})
    _tree(
        new,
        {f"{_PG}/0001_a.sql": "SELECT 1;", f"{_PG}/0002_b.sql": "SELECT 2;"},
    )
    (app / "current").symlink_to(old)
    etc = tmp_path / "etc"
    (etc / "systemd").mkdir(parents=True)
    (etc / "nginx").mkdir(parents=True)
    (etc / "nginx" / "ghsci-app.conf").write_text("server_tokens off; # old\n")
    stubs = {
        **_STUBS,
        "sudo": _HOST_STUBS["sudo"],
        "systemctl": _HOST_STUBS["systemctl"],
    }
    if sys.platform == "darwin":
        stubs["mv"] = _DARWIN_MV
    bindir = _stubs(tmp_path / "bin", stubs)
    log = tmp_path / "host.log"
    backup_env = tmp_path / "backup.env"
    backup_env.write_text("GHSCI_BACKUP_PG_PORT=5433\n")

    proc = subprocess.run(
        ["bash", str(_DEPLOY / "switch.sh"), new.name],
        capture_output=True,
        text=True,
        timeout=120,
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "APP": str(app),
            "LOG": str(log),
            "STATE": str(tmp_path / "state"),
            "INCR_RC": "1",
            "GHSCI_APP_DIR": str(app),
            "GHSCI_PULL_ROOT": str(tmp_path / "pull"),
            "GHSCI_DEPLOY_LOCK_HELD": "1",
            "GHSCI_SYSTEMD_DIR": str(etc / "systemd"),
            "GHSCI_NGINX_DIR": str(etc / "nginx"),
            "GHSCI_ASSET_STORE": str(tmp_path / "assets"),
            "GHSCI_AUTH_SENTINEL": str(tmp_path / "no-sentinel"),
            "GHSCI_BACKUP_ENV": str(backup_env),
            "GHSCI_BACKUP_STATE_DIR": str(tmp_path / "state"),
        },
    )
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0, out
    assert "no pre-switch snapshot, so no switch" in out
    host = log.read_text()
    assert "start ghsci-pg-backup-incr.service" in host
    assert "stop ghsci-api" not in host
    assert Path(os.readlink(app / "current")).name == old.name
    assert not (app / ".apply-blocked").exists()
