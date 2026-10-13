"""Tier 2 — the deploy drain gate must distinguish "dead" from "misconfigured".

`switch.sh` blocks admission, then waits for in-flight work to finish before it
stops services and flips the symlink. It asks the API how many leases are open.

The bug this pins: an API that does not ANSWER looked exactly like an API that
answers without seeing the admission marker, because the curl failure was
swallowed by `|| echo '{}'`. Both then hit `die`. So once a release failed to
start, every subsequent deploy died at this line — including
`switch.sh --rollback`, which runs the same gate. Recovery required editing the
`current` symlink by hand.

A dead API has no in-flight requests by definition, so it drains trivially. A
reachable one that cannot see the marker is a real misconfiguration and must
still abort, because it would keep admitting work while the tree is replaced.

The script is exercised as a script — the drain loop is shell, and asserting on
a Python re-implementation of it would test the re-implementation.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SWITCH = Path(__file__).resolve().parents[2] / "deploy" / "switch.sh"

# Bash cannot trap, reset or even list a signal that was ignored when it started,
# and that disposition survives exec. A pytest run launched asynchronously (`&`
# from a non-interactive shell, nohup, a CI step, a tool harness) starts with
# SIGINT ignored, every xdist worker inherits it, and so does the `bash -c` the
# test spawns: `trap 'exit 130' INT` then arms nothing, `kill -INT` is a no-op,
# and the script runs to its end. Same code, same assertions, red or green by how
# the suite was launched; TERM is never inherited ignored, so its twin never
# noticed. Re-exec through this to start bash with SIGINT at its default.
_EXEC_WITH_DEFAULT_SIGINT = (
    "import os, signal, sys;"
    "signal.signal(signal.SIGINT, signal.SIG_DFL);"
    "os.execvp(sys.argv[1], sys.argv[1:])"
)


def _drain_harness(
    tmp_path: Path,
    *,
    admission_response: str | None,
    refused_status: str | None = None,
    worker_pids: str = "",
    worker_ppid: str = "4242",
) -> str:
    """Run just the drain loop, with curl and pgrep replaced by stubs.

    `admission_response` of None means "API unreachable" — the stub exits
    non-zero exactly as curl does when the connection is refused.

    `refused_status` means the API ANSWERED and said no: `curl -f` exits 22
    the way it does on an HTTP error, while the status probe (no `-f`)
    reports the code. That pair is what tells a refusal from a dead socket.
    """

    body = _SWITCH.read_text()
    start = body.index('say "draining')
    end = body.index('say "drained"') + len('say "drained"')
    drain = body[start:end]

    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    if refused_status is not None:
        (stub_dir / "curl").write_text(
            "#!/usr/bin/env bash\n"
            'for a in "$@"; do [ "$a" = "-fsS" ] && exit 22; done\n'
            f"printf '%s' {refused_status}\n"
        )
    elif admission_response is None:
        (stub_dir / "curl").write_text("#!/usr/bin/env bash\nexit 7\n")
    else:
        (stub_dir / "curl").write_text(
            f"#!/usr/bin/env bash\nprintf '%s' {admission_response!r}\n"
        )
    # `pgrep -f` LISTS pids (one per line) and exits 1 when nothing matches —
    # not a count. Default: no workers, so the drain must not hang on the
    # process signal.
    (stub_dir / "pgrep").write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{tmp_path}/pgrep.args"\n'
        + (f"printf '%s\\n' {worker_pids}\n" if worker_pids else "exit 1\n")
    )
    # `ps -o pid=,ppid=,etime=,args= -p <pid>`: the last argument is the pid.
    # ppid is what separates an orphan from a live child, so it is the knob.
    (stub_dir / "ps").write_text(
        "#!/usr/bin/env bash\n"
        "pid=${@: -1}\n"
        f'printf "%s %s %s %s\\n" "$pid" "{worker_ppid}" "02:17:33" '
        '"python -m ghsci.orchestration.worker"\n'
    )
    for stub in ("curl", "pgrep", "ps"):
        (stub_dir / stub).chmod(0o755)

    # switch.sh's own `set` line: a pipeline that fails under -e (a grep that
    # matches nothing) aborts the deploy there, so it must abort here too.
    script = f"""
set -euo pipefail
say() {{ echo "==> $*"; }}
die() {{ echo "FAIL: $*" >&2; exit 1; }}
API="http://127.0.0.1:8000"
MARKER="{tmp_path}/marker"
DRAIN_TIMEOUT_S=20
SERVICE_USER=ghsci
{drain}
"""
    proc = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "PATH": f"{stub_dir}:{os.environ['PATH']}"},
    )
    return f"rc={proc.returncode}\n{proc.stdout}{proc.stderr}"


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_a_dead_api_drains_instead_of_locking_the_box_out(tmp_path: Path) -> None:
    """The recovery path. This is what made rollback impossible."""

    out = _drain_harness(tmp_path, admission_response=None)

    assert "rc=0" in out, out
    assert "not answering" in out
    assert "drained" in out


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_a_reachable_api_blind_to_the_marker_still_aborts(tmp_path: Path) -> None:
    """The check that must survive the fix: it would keep admitting work."""

    out = _drain_harness(
        tmp_path, admission_response='{"blocked":false,"shared_lease_count":0}'
    )

    assert "rc=1" in out, out
    assert "does not see the marker" in out


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_a_healthy_api_with_no_leases_drains_normally(tmp_path: Path) -> None:
    out = _drain_harness(
        tmp_path, admission_response='{"blocked":true,"shared_lease_count":0}'
    )

    assert "rc=0" in out, out
    assert "not answering" not in out
    assert "drained" in out


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_in_flight_leases_hold_the_gate_until_the_timeout(tmp_path: Path) -> None:
    """Draining must not be skipped just because the count never reaches zero."""

    out = _drain_harness(
        tmp_path, admission_response='{"blocked":true,"shared_lease_count":2}'
    )

    assert "rc=1" in out, out
    assert "drain timed out" in out
    assert "leases=2" in out


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_a_phase_running_inside_the_api_holds_the_gate(tmp_path: Path) -> None:
    """The report phase runs in the API process: no worker for pgrep to find,
    no lease. The drain read zero, stopped the API one second into a report,
    and systemd SIGKILLed it 30 s later. `executing` is what sees it."""

    out = _drain_harness(
        tmp_path,
        admission_response='{"blocked":true,"shared_lease_count":0,"executing":1}',
    )

    assert "rc=1" in out, out
    assert "drain timed out" in out
    assert "executing=1" in out


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_an_api_older_than_the_executing_field_still_drains(tmp_path: Path) -> None:
    """The switch runs the NEW release's script against the OLD, still-serving
    API. Without the field it must drain as it did before, not hang."""

    out = _drain_harness(
        tmp_path, admission_response='{"blocked":true,"shared_lease_count":0}'
    )

    assert "rc=0" in out, out
    assert "drained" in out


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_a_refused_probe_aborts_instead_of_draining_as_if_dead(tmp_path: Path) -> None:
    """A 401 is not silence. It means the gate is blind, so it must abort.

    This shipped: /api/v1/system/admission sat behind the admin gate, so on an
    auth-enforced host every deploy logged "API is not answering" about a
    healthy API and switched with neither the lease count nor the marker
    assertion in force.
    """

    out = _drain_harness(tmp_path, admission_response=None, refused_status="401")

    assert "rc=1" in out, out
    assert "REFUSED" in out
    assert "not answering" not in out


def _signal_switch(tmp_path: Path, signal_name: str) -> tuple[bool, str]:
    """Signal a shell running switch.sh's OWN cleanup and traps.

    Returns (marker still there?, stdout). The cleanup body and every trap line
    are lifted from the script rather than retyped, so narrowing them back fails
    here instead of passing against a copy of what used to run on the box.
    """

    body = _SWITCH.read_text()
    start = body.index("cleanup() {")
    end = body.index("\n", body.rindex("trap ", start, body.index('if [ "${1:-}"'))) + 1
    cleanup_and_traps = body[start:end]

    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    # cleanup shells out to the watchdog timer, which is not this test's subject
    # and is not installed on a dev machine.
    for stub in ("sudo", "systemctl"):
        (stub_dir / stub).write_text("#!/usr/bin/env bash\nexit 0\n")
        (stub_dir / stub).chmod(0o755)

    marker = tmp_path / "marker"
    marker.write_text("")
    script = f"""
set -uo pipefail
MARKER="{marker}"
{cleanup_and_traps}
( sleep 0.3; kill -{signal_name} $$ ) &
sleep 5
echo SWITCH-KEPT-GOING
"""
    proc = subprocess.run(
        [sys.executable, "-c", _EXEC_WITH_DEFAULT_SIGINT, "bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "PATH": f"{stub_dir}:{os.environ['PATH']}"},
    )
    return marker.exists(), proc.stdout


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
@pytest.mark.parametrize("signal_name", ["TERM", "INT"])
def test_a_signalled_switch_clears_the_marker_and_stops(
    tmp_path: Path, signal_name: str
) -> None:
    """A cancelled deploy must not leave the box refusing every write, and must
    not carry on switching either.

    The marker goes up BEFORE the drain, so a run that dies holding it strands
    the whole host: every mutating request is refused until the next successful
    deploy. That is how production wedged — one cancelled run, then "a factory
    reset is in progress" on every attempt to create a project.

    The second assertion is the subtle one. Trapping the signals with `cleanup`
    itself looks equivalent and is not: bash RESUMES the script after a handler
    returns, so the cleanup would run and the switch would then flip the symlink
    anyway — a cancel that deploys. The handlers must exit.
    """

    still_blocked, out = _signal_switch(tmp_path, signal_name)

    assert not still_blocked, "the admission marker outlived the signalled switch"
    assert "SWITCH-KEPT-GOING" not in out, out


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_a_worker_holding_the_drain_is_named_not_just_counted(tmp_path: Path) -> None:
    """`workers=1` for fifteen minutes is the least actionable message the deploy
    can end on: it is the same string whether a three-hour city run is halfway
    through or a stray process is sitting there that nothing will ever reap.
    Deciding between "wait longer" and "kill it" required shell access on the
    box. The timeout must carry pid, parent and elapsed time instead."""

    out = _drain_harness(
        tmp_path,
        admission_response='{"blocked":true,"shared_lease_count":0}',
        worker_pids="9001",
        worker_ppid="4242",
    )

    assert "rc=1" in out, out
    assert "drain timed out" in out
    assert "workers=1" in out
    assert "pid=9001 ppid=4242 elapsed=02:17:33" in out, out
    # A live parent means a real run: waiting longer is the remedy on offer.
    assert "ORPHAN" not in out
    assert "GHSCI_DRAIN_TIMEOUT_S" in out


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_a_reparented_worker_is_called_out_as_an_orphan(tmp_path: Path) -> None:
    """PPID 1 means the API that spawned it is gone. No amount of waiting can
    clear that, so the deploy must say so rather than let an operator raise the
    timeout and lose another fifteen minutes to the same wall."""

    out = _drain_harness(
        tmp_path,
        admission_response='{"blocked":true,"shared_lease_count":0}',
        worker_pids="9001",
        worker_ppid="1",
    )

    assert "rc=1" in out, out
    assert "pid=9001 ppid=1" in out, out
    assert "ORPHAN" in out


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_the_drain_counts_only_the_service_users_workers(tmp_path: Path) -> None:
    """CI runs on the production host, and its tests spawn the same worker
    module. Counted, those processes held a production deploy until it timed
    out. Only the API's own user's workers are in-flight production work."""

    _drain_harness(
        tmp_path, admission_response='{"blocked":true,"shared_lease_count":0}'
    )

    calls = (tmp_path / "pgrep.args").read_text().splitlines()
    assert calls, "the drain never consulted the process table"
    assert all(call.startswith("-u ghsci -f ") for call in calls), calls


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_a_non_integer_drain_timeout_is_refused_before_anything_runs(
    tmp_path: Path,
) -> None:
    """The timeout reaches bash arithmetic, which evaluates a variable's VALUE as
    an expression: `a[$(cmd)]` runs cmd. It must be rejected before the lock,
    the marker or anything else is touched."""

    pwned = tmp_path / "pwned"
    proc = subprocess.run(
        ["bash", str(_SWITCH), "some-release"],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            **os.environ,
            "GHSCI_APP_DIR": str(tmp_path),
            "GHSCI_DRAIN_TIMEOUT_S": f"a[$(touch {pwned})]",
        },
    )

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "must be a whole number of seconds" in proc.stderr
    assert not pwned.exists(), "the timeout value was executed"
    assert not (tmp_path / ".deploy.lock").exists(), "it ran past the guard"


def test_every_curl_in_switch_has_a_time_limit() -> None:
    """`--retry` does not bound a connection that is accepted and never answered.
    A wedged API — often the very reason for a deploy — would hang the switch
    forever, holding the deploy lock with the watchdog stopped."""

    calls = [
        line
        for line in _SWITCH.read_text().splitlines()
        if "curl " in line and not line.lstrip().startswith("#")
    ]
    assert calls
    missing = [line for line in calls if " -m " not in line]
    assert not missing, missing
