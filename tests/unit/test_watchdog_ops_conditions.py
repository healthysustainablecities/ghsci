"""Tier 2 — the watchdog's operational conditions: loud, rate-limited, never a restart.

Section 3 of ``deploy/systemd/ghsci-watchdog.sh`` judges conditions no restart
can fix — here, whether the backups are as fresh as the recovery point
objective requires. Each is a ``warn`` or a ``page`` logged under ``ghsci-ops``:
a warning at most hourly, a page at most every five minutes, so a condition
that persists stays visible without flooding the journal.

The script runs for real with ``curl``, ``systemctl`` and ``logger`` stubbed;
backup freshness is the mtime of the stamp files the backup units write.
"""

from __future__ import annotations

import importlib.util
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.unit.test_switch_rolls_back import _darwin_gnu

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "deploy" / "systemd" / "ghsci-watchdog.sh"


def _stub(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


class Box:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.bin = tmp / "bin"
        self.bin.mkdir()
        _darwin_gnu(self.bin)
        self.calls = tmp / "calls"
        self.calls.mkdir()
        self.backup_env = tmp / "etc" / "backup.env"
        self.state = tmp / "var-lib-ghsci-backup"
        self.archive = tmp / "auth-archive"
        self.litestream_conf = tmp / "etc" / "litestream.yml"
        _stub(self.bin / "curl", "exit 0\n")
        _stub(
            self.bin / "systemctl",
            f'echo "$*" >> "{self.calls}/systemctl"\n'
            'case "$*" in\n'
            '  *"is-active --quiet ghsci-litestream.service"*) exit "${LITESTREAM_RC:-0}" ;;\n'
            '  *"is-enabled --quiet ghsci-auth-backup.timer"*) exit "${AUTH_TIMER_RC:-1}" ;;\n'
            "esac\nexit 0\n",
        )
        _stub(self.bin / "logger", f'echo "$*" >> "{self.calls}/logger"\n')

    def configure(self) -> None:
        self.backup_env.parent.mkdir(parents=True, exist_ok=True)
        self.backup_env.write_text("GHSCI_BACKUP_S3_BUCKET=b\n")

    def stamp(self, relative: str, age_s: float, content: str = "") -> Path:
        path = self.state / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        when = time.time() - age_s
        os.utime(path, (when, when))
        return path

    def fresh(self) -> None:
        self.stamp("pg/archive-check.ok", 300)
        self.stamp("pg/backup-diff.ok", 3600)
        self.stamp("grid/copy.ok", 600)
        self.stamp("drills/latest.json", 86400, '{\n  "status": "pass"\n}\n')

    def run(self, **env: str) -> str:
        proc = subprocess.run(
            ["bash", str(_SCRIPT)],
            capture_output=True,
            text=True,
            timeout=60,
            env={
                **os.environ,
                "PATH": f"{self.bin}:{os.environ['PATH']}",
                "GHSCI_WATCHDOG_RETRIES": "1",
                "GHSCI_WATCHDOG_GAP": "0",
                "GHSCI_WATCHDOG_STATE_DIR": str(self.tmp / "run-state"),
                "GHSCI_BACKUP_ENV": str(self.backup_env),
                "GHSCI_BACKUP_STATE_DIR": str(self.state),
                "GHSCI_LITESTREAM_CONF": str(self.litestream_conf),
                "GHSCI_BACKUP_DIR": str(self.archive),
                # Backups only: this machine's own disks, memory and TLS, and
                # any heartbeat, are tests/unit/test_watchdog_alerting.py's.
                "GHSCI_WATCHDOG_DISKS": "",
                "GHSCI_WATCHDOG_MEMINFO": str(self.tmp / "no-meminfo"),
                "GHSCI_WATCHDOG_PSI_MEMORY": str(self.tmp / "no-psi"),
                "GHSCI_WATCHDOG_TLS_HOST": "none",
                "GHSCI_OPS_ENV": str(self.tmp / "no-ops.env"),
                **env,
            },
        )
        assert proc.returncode == 0, proc.stderr
        return self.ops()

    def ops(self) -> str:
        path = self.calls / "logger"
        lines = path.read_text().splitlines() if path.exists() else []
        return "\n".join(line for line in lines if "ghsci-ops" in line)

    def systemctl(self) -> str:
        path = self.calls / "systemctl"
        return path.read_text() if path.exists() else ""


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def test_unconfigured_backups_are_a_warning_not_silence(box: Box) -> None:
    ops = box.run()
    assert "-p daemon.warning WARN: off-host backups are NOT configured" in ops


def test_a_warning_is_repeated_hourly_not_every_tick(box: Box) -> None:
    box.run()
    box.run()
    assert box.ops().count("NOT configured") == 1
    box.run(GHSCI_WATCHDOG_WARN_EVERY_S="0")
    assert box.ops().count("NOT configured") == 2


def test_fresh_backups_say_nothing(box: Box) -> None:
    box.configure()
    box.fresh()
    assert box.run() == ""


@pytest.mark.parametrize(
    ("age_s", "level"),
    [(30 * 60, None), (90 * 60, "WARN"), (3 * 3600, "PAGE")],
)
def test_the_recovery_point_is_judged_against_the_one_hour_objective(
    box: Box, age_s: int, level: str | None
) -> None:
    box.configure()
    box.fresh()
    box.stamp("pg/archive-check.ok", age_s)
    ops = box.run()
    if level is None:
        assert ops == ""
    else:
        assert f"{level}: the newest WAL archive proven off the box" in ops


def test_a_grid_copy_that_stopped_pages(box: Box) -> None:
    box.configure()
    box.fresh()
    box.stamp("grid/copy.ok", 3 * 3600)
    assert "PAGE: the newest copy of the grid files is 3h0m old" in box.run()


def test_a_page_is_logged_as_an_error(box: Box) -> None:
    box.configure()
    box.fresh()
    box.stamp("pg/backup-diff.ok", 3 * 86400)
    assert (
        "-p daemon.err PAGE: the newest Postgres base backup is 3d0h old" in box.run()
    )


def test_configured_but_never_backed_up_pages(box: Box) -> None:
    box.configure()
    ops = box.run()
    assert (
        "PAGE: the newest WAL archive proven off the box (the recovery point): there is none yet"
        in ops
    )
    assert "PAGE: the newest Postgres base backup: there is none yet" in ops
    assert "WARN: the last restore drill: there is none yet" in ops


def test_a_failed_restore_drill_pages(box: Box) -> None:
    box.configure()
    box.fresh()
    box.stamp("drills/latest.json", 3600, '{\n  "status": "fail"\n}\n')
    assert "PAGE: the last restore drill FAILED" in box.run()


def test_identity_replication_that_stopped_pages(box: Box) -> None:
    box.configure()
    box.fresh()
    box.litestream_conf.write_text("dbs: []\n")
    assert "PAGE: ghsci-litestream.service is not running" in box.run(LITESTREAM_RC="3")
    assert box.run(LITESTREAM_RC="0").count("ghsci-litestream") == 1  # not again


def test_the_local_identity_snapshot_is_judged_once_its_timer_is_on(box: Box) -> None:
    box.configure()
    box.fresh()
    assert "identity snapshot" not in box.run()  # timer off: not yet expected
    ops = box.run(AUTH_TIMER_RC="0")
    assert "PAGE: the newest local identity snapshot: there is none yet" in ops
    box.archive.mkdir()
    generation = box.archive / "auth.sqlite.20270116T010000Z"
    generation.write_text("")
    (box.archive / "auth.sqlite.20270116T020000Z.partial").write_text("")
    os.utime(generation, (time.time() - 3 * 3600,) * 2)
    assert "WARN: the newest local identity snapshot is 3h0m old" in box.run(
        AUTH_TIMER_RC="0", GHSCI_WATCHDOG_WARN_EVERY_S="0"
    )


def test_operational_conditions_never_restart_anything(box: Box) -> None:
    box.configure()
    box.litestream_conf.write_text("dbs: []\n")
    box.run(LITESTREAM_RC="3", AUTH_TIMER_RC="0")
    for call in box.systemctl().splitlines():
        assert call.split()[0] in ("is-active", "is-enabled"), call


def test_the_thresholds_are_the_ones_the_docs_and_status_report_use() -> None:
    spec = importlib.util.spec_from_file_location(
        "backup_config", _ROOT / "deploy" / "backup_config.py"
    )
    assert spec is not None and spec.loader is not None
    bc = importlib.util.module_from_spec(spec)
    sys.modules["backup_config"] = bc
    spec.loader.exec_module(bc)
    script = _SCRIPT.read_text()

    def shell(variable: str) -> tuple[int, int]:
        match = re.search(rf'^{variable}="(\d+) (\d+)"', script, re.M)
        assert match, variable
        return int(match.group(1)), int(match.group(2))

    assert {
        "recovery_point": shell("RECOVERY_POINT_AGE"),
        "base_backup": shell("BASE_BACKUP_AGE"),
        "grid_files": shell("GRID_FILES_AGE"),
        "identity_archive": shell("IDENTITY_ARCHIVE_AGE"),
        "restore_drill": shell("RESTORE_DRILL_AGE"),
    } == bc.THRESHOLDS
