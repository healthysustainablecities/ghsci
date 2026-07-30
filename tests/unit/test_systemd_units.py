"""Tier 2 — the systemd units must point wholly at the release symlink.

These assertions look pedantic and are not. ``ghsci-api.service`` spawns apply
workers as ``python -m ghsci.orchestration.worker``, and a child interpreter puts
its working directory on ``sys.path``. If ``ExecStart`` moved to
``current/venv/`` while ``WorkingDirectory`` stayed at ``/opt/ghsci``, the worker
would import ``ghsci`` from the stale top-level checkout instead of the release —
a version mismatch *inside a single apply*, with the parent on one revision and
its worker on another, and nothing anywhere reporting a problem.

The same class of error is why ``release.env`` is asserted here: without it an
immutable release resolves ``code_version()`` to ``unknown`` and every run and
incident row loses the revision it exists to identify. A unit file is not
covered by any other test, so this is where a bad edit gets caught.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_UNITS = Path(__file__).resolve().parents[2] / "deploy" / "systemd"
_RELEASE_ROOT = "/opt/ghsci/current"


def _directives(name: str) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    for line in (_UNITS / name).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values.setdefault(key, []).append(value)
    return values


@pytest.mark.parametrize("unit", ["ghsci-api.service", "ghsci-web.service"])
def test_execstart_and_workingdirectory_both_point_at_the_release(unit: str) -> None:
    directives = _directives(unit)
    assert directives["WorkingDirectory"] == [_RELEASE_ROOT]
    assert directives["ExecStart"][0].count(_RELEASE_ROOT) >= 1, (
        "ExecStart must run out of the release, not a mutable checkout"
    )


@pytest.mark.parametrize("unit", ["ghsci-api.service", "ghsci-web.service"])
def test_release_env_is_loaded_last_and_optional(unit: str) -> None:
    """Order matters: systemd applies repeated ``EnvironmentFile=`` in order and
    the later file wins, so the release-local one has to come after the host's.
    The ``-`` prefix matters too — rolling back to a release built before
    ``release.env`` existed must still boot."""
    files = _directives(unit)["EnvironmentFile"]
    assert files[-1] == f"-{_RELEASE_ROOT}/release.env"
    assert "/opt/ghsci/.env" in files


def test_api_unit_runs_the_release_interpreter() -> None:
    """The venv is what the apply worker inherits — ``worker_runner`` spawns
    ``sys.executable``. A stale interpreter here means a stale DuckDB for every
    apply, which is the exact failure this whole change exists to stop."""
    exec_start = _directives("ghsci-api.service")["ExecStart"][0]
    assert exec_start.startswith(f"{_RELEASE_ROOT}/venv/bin/uvicorn")
