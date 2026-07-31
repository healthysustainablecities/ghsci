"""Tier 2 — the systemd units must resolve to the right release, and the two
units mean *different* things by "the right release".

``ghsci-api.service`` points wholly at the ``current`` symlink. These assertions
look pedantic and are not: it spawns apply workers as
``python -m ghsci.orchestration.worker``, and a child interpreter puts its working
directory on ``sys.path``. If ``ExecStart`` moved to ``current/venv/`` while
``WorkingDirectory`` stayed at ``/opt/ghsci``, the worker would import ``ghsci``
from the stale top-level checkout instead of the release — a version mismatch
*inside a single apply*, parent on one revision and worker on another, with
nothing anywhere reporting a problem.

``ghsci-web@.service`` must do the exact opposite, and that is the point of it
being a template. It is legacy: the adapter-node server, retained only so a
rollback to a pre-static release has something to start. Anchoring it to
``current`` is what the migration had to fix — after the flip that symlink points
at a static release containing no Node server, so a crash or a reboot would
restart the unit against a ``build/`` with no ``index.js`` and fail in a loop.

The same class of error is why ``release.env`` is asserted here: without it an
immutable release resolves ``code_version()`` to ``unknown`` and every run and
incident row loses the revision it exists to identify. A unit file is not covered
by any other test, so this is where a bad edit gets caught.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_UNITS = Path(__file__).resolve().parents[2] / "deploy" / "systemd"
_RELEASE_ROOT = "/opt/ghsci/current"
_PINNED_ROOT = "/opt/ghsci/releases/%i"


def _directives(name: str) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    for line in (_UNITS / name).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values.setdefault(key, []).append(value)
    return values


def test_api_execstart_and_workingdirectory_both_point_at_the_release() -> None:
    directives = _directives("ghsci-api.service")
    assert directives["WorkingDirectory"] == [_RELEASE_ROOT]
    assert directives["ExecStart"][0].count(_RELEASE_ROOT) >= 1, (
        "ExecStart must run out of the release, not a mutable checkout"
    )


def test_api_release_env_is_loaded_last_and_optional() -> None:
    """Order matters: systemd applies repeated ``EnvironmentFile=`` in order and
    the later file wins, so the release-local one has to come after the host's.
    The ``-`` prefix matters too — rolling back to a release built before
    ``release.env`` existed must still boot."""
    files = _directives("ghsci-api.service")["EnvironmentFile"]
    assert files[-1] == f"-{_RELEASE_ROOT}/release.env"
    assert "/opt/ghsci/.env" in files


def test_api_unit_runs_the_release_interpreter() -> None:
    """The venv is what the apply worker inherits — ``worker_runner`` spawns
    ``sys.executable``. A stale interpreter here means a stale DuckDB for every
    apply, which is the exact failure this whole change exists to stop."""
    exec_start = _directives("ghsci-api.service")["ExecStart"][0]
    assert exec_start.startswith(f"{_RELEASE_ROOT}/venv/bin/uvicorn")


def test_the_legacy_web_unit_is_a_template() -> None:
    """A plain ``ghsci-web.service`` cannot be pinned to a release, and an
    unpinnable legacy unit is the failure this template exists to prevent."""
    assert (_UNITS / "ghsci-web@.service").is_file()
    assert not (_UNITS / "ghsci-web.service").exists(), (
        "the unpinned unit must be gone — it would restart through `current`"
    )


def test_the_legacy_web_unit_never_resolves_through_current() -> None:
    """The whole reason it is a template. After the migration ``current`` holds a
    static release with no Node server; a unit anchored there would be restarted
    into a loop by any crash or reboot."""
    directives = _directives("ghsci-web@.service")
    assert directives["WorkingDirectory"] == [_PINNED_ROOT]
    # The interpreter comes first ("/usr/bin/node <dir>"), so this is a
    # containment check, not a prefix one.
    assert _PINNED_ROOT in directives["ExecStart"][0]
    for values in directives.values():
        for value in values:
            assert _RELEASE_ROOT not in value, (
                f"legacy unit must not reference {_RELEASE_ROOT}: {value}"
            )


def test_the_legacy_web_unit_stops_when_its_release_is_pruned() -> None:
    """Without the condition the unit flaps against a deleted release instead of
    simply not starting."""
    directives = _directives("ghsci-web@.service")
    assert directives["ConditionPathExists"] == [f"{_PINNED_ROOT}/web/build/index.js"]


def test_the_frontend_monitor_has_no_restart_authority() -> None:
    """It probes the public URL, where every failure mode — nginx config, asset
    permissions, TLS, a half-applied switch — is one that restarting a service
    cannot repair. A ``Restart=`` here would turn a broken page into a restart
    loop. The API watchdog keeps restart authority for the wedged event loop it
    can actually fix."""
    directives = _directives("ghsci-frontend-monitor.service")
    assert "Restart" not in directives
    assert directives["Type"] == ["oneshot"]


def test_the_api_watchdog_still_restarts_only_the_api() -> None:
    """Guards the split: adding the frontend monitor must not have widened what
    the watchdog is willing to restart."""
    script = (_UNITS / "ghsci-watchdog.sh").read_text()
    assert "systemctl restart ghsci-api" in script
    assert "restart ghsci-web" not in script
    assert "restart nginx" not in script
