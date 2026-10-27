"""Tier 2 — the host-wide test lock: one holder at a time, none once it dies.

The reference project's parity test takes it so that the CI runners, which share
one machine, run one copy of it at a time (``tests/_support/host_lock.py``). The
holders here are separate processes, as xdist workers and CI jobs are.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from tests._support.host_lock import host_lock

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]

# Takes the lock, writes when it held it and how long it waited, then holds it.
_HOLDER = """
import sys, time
from pathlib import Path
from tests._support.host_lock import host_lock

lock, log, hold = Path(sys.argv[1]), Path(sys.argv[2]), float(sys.argv[3])
with host_lock(lock, timeout_s=60) as waited:
    start = time.time()
    with log.open("a") as out:
        out.write(f"held {start} {waited}\\n")
    time.sleep(hold)
    end = time.time()
with log.open("a") as out:
    out.write(f"released {start} {end}\\n")
"""


def _holder(lock: Path, log: Path, hold_s: float) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(lock), str(log), str(hold_s)],
        cwd=_ROOT,
        env={**os.environ, "PYTHONPATH": str(_ROOT)},
    )


def _lines(log: Path, kind: str) -> list[list[float]]:
    if not log.exists():
        return []
    return [
        [float(field) for field in line.split()[1:]]
        for line in log.read_text().splitlines()
        if line.startswith(kind + " ")
    ]


def _wait_for(predicate: Callable[[], object], timeout_s: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        assert time.monotonic() < deadline, "the holder never took the lock"
        time.sleep(0.05)


def test_two_processes_hold_it_one_after_the_other(tmp_path: Path) -> None:
    lock, log = tmp_path / "heavy.lock", tmp_path / "log"
    holders = [_holder(lock, log, 1.0) for _ in range(2)]
    assert [holder.wait(timeout=60) for holder in holders] == [0, 0]

    (first_start, first_end), (second_start, second_end) = sorted(
        _lines(log, "released")
    )
    assert first_end <= second_start, "both held the lock at once"
    # The second one waited for the first, rather than finding it free.
    assert max(waited for _, waited in _lines(log, "held")) >= 0.5


def test_a_holder_killed_mid_run_leaves_it_free(tmp_path: Path) -> None:
    """The kernel's OOM killer ends a worker with SIGKILL: no ``finally`` runs."""
    lock, log = tmp_path / "heavy.lock", tmp_path / "log"
    holder = _holder(lock, log, 600.0)
    try:
        _wait_for(lambda: _lines(log, "held"))
        with pytest.raises(pytest.fail.Exception, match="waited"):
            with host_lock(lock, timeout_s=0.2):
                pass
        holder.send_signal(signal.SIGKILL)
        assert holder.wait(timeout=30) == -signal.SIGKILL
    finally:
        holder.kill()

    with host_lock(lock, timeout_s=5.0) as waited:
        assert waited < 5.0


def test_a_waiter_out_of_time_fails_by_name(tmp_path: Path) -> None:
    lock = tmp_path / "heavy.lock"
    with host_lock(lock, timeout_s=1.0):
        with pytest.raises(
            pytest.fail.Exception, match=r"waited 0\.2 s for .*heavy\.lock"
        ):
            with host_lock(lock, timeout_s=0.2):
                pass
