"""Tier 2 — ``release.sh`` must be able to kill the smoke server it starts.

The smoke server is backgrounded from a subshell, so without ``exec`` whether
``$!`` names the server or merely the wrapper around it is left to bash. When it
names the wrapper, ``cleanup``'s kill reaps that and uvicorn is orphaned to init
— still holding the release tree it was started from, which by then has been
unlinked, so that disk is never reclaimed either.

Nothing reports this. ``$SMOKE_DIR`` is removed, the trap returns 0, and the
release is published normally; the only symptom is an idle uvicorn per deploy.
Found in production at 23 strays, ~6 GiB RSS, the oldest seven days up.

**Only the ``exec`` direction is asserted.** Whether the unfixed form leaks is
bash-implementation-specific: bash 5 often elides the fork for the last command
in a subshell, so the same shape that stranded 23 servers on the Ubuntu box
cleans up perfectly on a GitHub runner. That makes "no exec leaks" untestable as
a portable claim — and irrelevant, because the contract we depend on is the
positive one: with ``exec``, ``$!`` is the server on every bash.

A survival marker is used rather than ``pgrep``: the stub writes a file only if
it outlived the kill, which neither races nor risks matching this test's own
command line. Output goes to ``/dev/null`` for the same reason the real script
logs to a file — an orphan holding the parent's stdout pipe hangs the reader.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
_RELEASE_SH = _DEPLOY / "release.sh"
_REAP_SH = _DEPLOY / "reap-orphan-smoke-servers.sh"


def _survives_kill(tmp_path: Path, *, use_exec: bool) -> bool:
    """Background a stub the way release.sh backgrounds uvicorn, kill `$!`, and
    report whether the stub was still running afterwards."""
    marker = tmp_path / "survived"
    stub = tmp_path / "stub.sh"
    stub.write_text(f"#!/bin/bash\nsleep 1\ntouch {marker}\n")
    stub.chmod(0o755)

    subprocess.run(
        [
            "bash",
            "-c",
            f"( cd / && {'exec ' if use_exec else ''}{stub} ) >/dev/null 2>&1 &\n"
            "pid=$!\n"
            "sleep 0.2\n"
            'kill "$pid" 2>/dev/null\n'
            'wait "$pid" 2>/dev/null\n'
            "sleep 1.5\n",  # past the stub's touch, had it lived
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return marker.exists()


def test_exec_makes_the_backgrounded_pid_the_server_itself(tmp_path: Path) -> None:
    """The invariant cleanup depends on: kill `$!` and the server is actually gone.

    The negative case — that omitting `exec` strands it — is deliberately not
    asserted; see the module docstring. It holds on the deployment target and not
    on every bash, so testing it would pin the interpreter rather than the fix.
    """
    assert _survives_kill(tmp_path, use_exec=True) is False


def test_release_execs_the_smoke_server_so_cleanup_can_reap_it() -> None:
    body = _RELEASE_SH.read_text()
    # The launch line itself, not merely the word `exec` somewhere in the file.
    assert "( cd / && exec env -i " in body, (
        "release.sh must exec the smoke server from its subshell; without it "
        "cleanup's `kill $SMOKE_PID` reaps the wrapper and leaks one uvicorn "
        "per deploy"
    )


# --- the reaper's selector -------------------------------------------------
# Both are real cmdlines off the production box. They differ only in where the
# uvicorn ARGUMENT points: a smoke server names its own release, the live unit
# names `current/`. The python interpreter path is a resolved release in BOTH,
# which is exactly the trap — a selector keyed on that would kill production.

_STRAY_CMDLINE = (
    "/opt/ghsci/releases/20260731T132321Z-4bb20388/venv/bin/python "
    "/opt/ghsci/releases/20260731T132321Z-4bb20388/venv/bin/uvicorn "
    "ghsci.api:create_app_from_deployment --factory --host 127.0.0.1 --port 57715"
)
_LIVE_CMDLINE = (
    "/opt/ghsci/releases/20260807T001456Z-9fb43d27/venv/bin/python "
    "/opt/ghsci/current/venv/bin/uvicorn "
    "ghsci.api:create_app_from_deployment --factory --host 127.0.0.1 --port 8000"
)


def _reaper_pattern() -> str:
    for line in _REAP_SH.read_text().splitlines():
        if line.startswith("PATTERN="):
            return line.partition("=")[2].strip().strip("'\"")
    raise AssertionError("reap-orphan-smoke-servers.sh defines no PATTERN")


def test_reaper_pattern_matches_a_stray_smoke_server() -> None:
    assert re.search(_reaper_pattern(), _STRAY_CMDLINE) is not None


def test_reaper_pattern_does_not_match_the_live_server() -> None:
    assert re.search(_reaper_pattern(), _LIVE_CMDLINE) is None, (
        "the selector would match production's own cmdline — reaping would take "
        "the site down"
    )


def test_reaper_excludes_the_live_pid_explicitly_not_only_by_pattern() -> None:
    """The pattern is a convenience; the MainPID filter is the actual guard.

    An ExecStart that ever resolved `current/` to its release would bring the
    live server into the pattern, so the pattern must not be the only thing
    standing between this script and an outage.
    """
    body = _REAP_SH.read_text()
    assert 'grep -vx "$LIVE"' in body
    assert "MainPID" in body
