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
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SWITCH = Path(__file__).resolve().parents[2] / "deploy" / "switch.sh"


def _drain_harness(
    tmp_path: Path,
    *,
    admission_response: str | None,
    refused_status: str | None = None,
    allow_refused: bool = False,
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
    # No workers running; the drain must not hang on the process signal.
    (stub_dir / "pgrep").write_text("#!/usr/bin/env bash\necho 0\n")
    for stub in ("curl", "pgrep"):
        (stub_dir / stub).chmod(0o755)

    script = f"""
set -uo pipefail
say() {{ echo "==> $*"; }}
die() {{ echo "FAIL: $*" >&2; exit 1; }}
API="http://127.0.0.1:8000"
MARKER="{tmp_path}/marker"
DRAIN_TIMEOUT_S=20
ALLOW_REFUSED_PROBE="{"1" if allow_refused else "0"}"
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


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")
def test_the_refusal_escape_hatch_proceeds_but_says_so(tmp_path: Path) -> None:
    """The transition deploy: the OLD API is the one refusing, so the release
    that makes the route public cannot switch without this. It must be loud —
    the barrier really is off for that one switch."""

    out = _drain_harness(
        tmp_path,
        admission_response=None,
        refused_status="401",
        allow_refused=True,
    )

    assert "rc=0" in out, out
    assert "NOT in force" in out
    assert "drained" in out
