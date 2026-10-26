"""Branch logic of ``deploy/systemd/ghsci-watchdog.sh``.

The watchdog decides whether to restart production, so its two branches must be
exact:
- ``/health`` (liveness) fails  → restart ghsci-api.
- ``/health`` ok, ``/ready`` fails → log-only to journald, NEVER restart (a busy
  DB must not trigger a restart mid-analysis — the incident we fixed).
- both ok → do nothing.

``curl``/``systemctl``/``logger`` are stubbed on ``PATH``; each stub records its
invocation to a file so the test asserts what the script *did*.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = [pytest.mark.e2e]

_SCRIPT = (
    Path(__file__).resolve().parents[2] / "deploy" / "systemd" / "ghsci-watchdog.sh"
)


def _stub(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


def _run(tmp_path: Path, *, health_ok: bool, ready_ok: bool) -> dict[str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls"
    calls.mkdir()
    # Fake curl: last arg is the URL; succeed/fail per which endpoint + the flags.
    _stub(
        bindir / "curl",
        f"""url="${{@: -1}}"
case "$url" in
  *health) exit {0 if health_ok else 7} ;;
  *ready)  exit {0 if ready_ok else 7} ;;
esac
exit 7
""",
    )
    _stub(bindir / "systemctl", f'echo "$*" >> "{calls}/systemctl"\n')
    _stub(bindir / "logger", f'echo "$*" >> "{calls}/logger"\n')

    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "GHSCI_WATCHDOG_RETRIES": "1",  # single attempt → deterministic + fast
        "GHSCI_WATCHDOG_GAP": "0",
        "GHSCI_WATCHDOG_TIMEOUT": "1",
        # These tests are the restart branches. The operational conditions
        # (backups, disk, ...) make read-only systemctl calls and log on their
        # own; tests/unit/test_watchdog_ops_conditions.py covers them.
        "GHSCI_WATCHDOG_OPS_CHECKS": "0",
        "GHSCI_WATCHDOG_STATE_DIR": str(tmp_path / "state"),
        # No heartbeat URL, whatever this host's /etc/ghsci/ops.env says.
        "GHSCI_OPS_ENV": str(tmp_path / "no-ops.env"),
    }
    proc = subprocess.run(
        ["bash", str(_SCRIPT)], env=env, capture_output=True, text=True, timeout=30
    )
    assert proc.returncode == 0, proc.stderr
    return {
        "systemctl": (calls / "systemctl").read_text()
        if (calls / "systemctl").exists()
        else "",
        "logger": (calls / "logger").read_text() if (calls / "logger").exists() else "",
    }


def test_wedged_loop_restarts(tmp_path: Path) -> None:
    out = _run(tmp_path, health_ok=False, ready_ok=True)
    assert "restart ghsci-api" in out["systemctl"]
    assert "ghsci-watchdog" in out["logger"]  # logged the restart


def test_ready_failure_logs_but_never_restarts(tmp_path: Path) -> None:
    out = _run(tmp_path, health_ok=True, ready_ok=False)
    assert out["systemctl"] == ""  # the busy/deadlocked DB must NOT restart the API
    assert "ghsci-readiness" in out["logger"]


def test_all_healthy_is_a_noop(tmp_path: Path) -> None:
    out = _run(tmp_path, health_ok=True, ready_ok=True)
    assert out["systemctl"] == ""
    assert out["logger"] == ""
