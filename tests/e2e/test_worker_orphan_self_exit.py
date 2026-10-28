"""Tier 5 — an orphaned apply worker self-terminates (releases the project-DB lock).

Reproduces the real OS behaviour behind the orphan/lock issue: a subprocess child
SURVIVES its parent's death (reparented to PID 1). With the **pipe-EOF watchdog**
installed (the parent holds the write end of a liveness pipe whose read end the
child inherits + watches), the child must instead exit on its own the instant the
parent dies — so no orphan lingers holding the DuckDB lock.

The parent→child pair mirrors ``spawn_worker``'s real wiring (liveness `os.pipe()`,
the read fd passed via `GHSCI_PARENT_LIVENESS_FD`); killing the parent ``-9`` orphans
the child exactly like a ``kill -9`` of uvicorn or a ``uvicorn --reload`` restart.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

import pytest


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # exists but not ours
        return True
    return True


@pytest.mark.e2e
def test_orphaned_worker_self_terminates(tmp_path) -> None:
    child_pid_file = tmp_path / "child.pid"
    watching_file = tmp_path / "child.watching"

    # C: install the REAL watchdog (reads the inherited liveness fd named by the
    # env var), say so, then sleep long. Only the watchdog can make it exit.
    child_py = tmp_path / "child.py"
    child_py.write_text(
        "import time\n"
        "import ghsci.orchestration.worker as w\n"
        "w._install_parent_death_watch()\n"
        f"open({str(watching_file)!r}, 'w').close()\n"
        "for _ in range(600):\n"
        "    time.sleep(0.1)\n"
    )
    # P: create the liveness pipe, spawn C inheriting the READ end (+ env), keep the
    # WRITE end open, record C's pid, then sleep. Killing P closes the write end.
    parent_py = tmp_path / "parent.py"
    parent_py.write_text(
        "import os, subprocess, sys, time, pathlib\n"
        "life_r, life_w = os.pipe()\n"
        f"c = subprocess.Popen([sys.executable, {str(child_py)!r}],\n"
        "    pass_fds=(life_r,),\n"
        "    env={**os.environ, 'GHSCI_PARENT_LIVENESS_FD': str(life_r)})\n"
        "os.close(life_r)  # parent keeps only the write end (the liveness token)\n"
        f"pathlib.Path({str(child_pid_file)!r}).write_text(str(c.pid))\n"
        "for _ in range(600):\n"
        "    time.sleep(0.1)\n"
    )

    parent = subprocess.Popen([sys.executable, str(parent_py)])
    child_pid: int | None = None
    try:
        deadline = time.time() + 10
        while not child_pid_file.exists() and time.time() < deadline:
            time.sleep(0.05)
        assert child_pid_file.exists(), "child process never started"
        child_pid = int(child_pid_file.read_text())

        # The child imports the worker module before it watches, which on a
        # loaded CI host can take longer than any fixed pause: wait until it
        # says it is watching. A parent killed earlier would test nothing.
        deadline = time.time() + 60
        while not watching_file.exists() and time.time() < deadline:
            time.sleep(0.05)
        assert watching_file.exists(), "the child never installed its watchdog"
        time.sleep(0.2)  # let the watchdog thread block on the pipe read
        assert _alive(child_pid), "child should be alive while its parent lives"

        # Orphan it: hard-kill the parent (no cleanup runs — the failure mode).
        parent.kill()
        parent.wait(timeout=5)

        # The watchdog must see EOF and os._exit. A passing run exits at once;
        # the deadline only bounds a scheduler starved by the other runners.
        deadline = time.time() + 30
        while _alive(child_pid) and time.time() < deadline:
            time.sleep(0.1)
        assert not _alive(child_pid), (
            "orphaned worker did NOT self-terminate — it would keep the "
            "project-DB write lock and force a reaper on the next API boot"
        )
    finally:
        if parent.poll() is None:
            parent.kill()
        if child_pid is not None and _alive(child_pid):
            try:
                os.kill(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
