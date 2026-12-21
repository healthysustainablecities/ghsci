"""Tier 2 — the systemd units must resolve wholly to the release symlink.

These assertions look pedantic and are not. ``ghsci-api.service`` spawns apply
workers as ``python -m ghsci.orchestration.worker``, and a child interpreter puts
its working directory on ``sys.path``. If ``ExecStart`` moved to
``current/venv/`` while ``WorkingDirectory`` stayed at ``/opt/ghsci``, the worker
would import ``ghsci`` from the stale top-level checkout instead of the release —
a version mismatch *inside a single apply*, parent on one revision and worker on
another, with nothing anywhere reporting a problem.

The same class of error is why ``release.env`` is asserted here: without it an
immutable release resolves ``code_version()`` to ``unknown`` and every run and
incident row loses the revision it exists to identify. A unit file is not covered
by any other test, so this is where a bad edit gets caught.

The frontend monitor is asserted to have NO restart authority, which is a
deliberate split from the API watchdog rather than an oversight — see its test.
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


def test_api_requires_the_storage_volume_to_be_mounted() -> None:
    """Storage lives on the vdb volume, so the mount is a hard prerequisite.

    Unmounted, ``/mnt/work`` is an ordinary empty directory on the root disk. The
    API would find no database, create one, re-seed the built-in example, and
    serve a confidently empty instance while the real data sat on the unmounted
    volume — with every health check passing. ``RequiresMountsFor`` turns that
    into a refusal to start.

    Asserted against the production template rather than a constant: if
    ``DATA_DIR`` moves to another volume and this dependency is not moved with
    it, the silent-empty-instance mode comes straight back.
    """
    required = _directives("ghsci-api.service").get("RequiresMountsFor", [])
    assert required, "ghsci-api.service must declare RequiresMountsFor"

    env_example = (_UNITS.parents[0] / ".env.production.example").read_text()
    data_dir = next(
        line.partition("=")[2].strip()
        for line in env_example.splitlines()
        if line.startswith("GHSCI_STORAGE__DATA_DIR=")
    )
    assert any(data_dir.startswith(m) for m in required), (
        f"DATA_DIR {data_dir!r} is not covered by RequiresMountsFor={required!r}"
    )


def test_api_unit_runs_the_release_interpreter() -> None:
    """The venv is what the apply worker inherits — ``worker_runner`` spawns
    ``sys.executable``. A stale interpreter here means a stale DuckDB for every
    apply, which is the exact failure this whole change exists to stop."""
    exec_start = _directives("ghsci-api.service")["ExecStart"][0]
    assert exec_start.startswith(f"{_RELEASE_ROOT}/venv/bin/uvicorn")


def test_the_frontend_monitor_has_no_restart_authority() -> None:
    """It probes the public URL, where every failure mode — nginx config, asset
    permissions, TLS, a half-applied switch — is one that restarting a service
    cannot repair. A ``Restart=`` here would turn a broken page into a restart
    loop. The API watchdog keeps restart authority for the wedged event loop it
    can actually fix."""
    directives = _directives("ghsci-frontend-monitor.service")
    assert "Restart" not in directives
    assert directives["Type"] == ["oneshot"]


def test_alerting_settings_are_optional_for_the_watchdog_and_the_monitor() -> None:
    """Heartbeat URLs live in a root-only file systemd reads for the unit. The
    ``-`` keeps a box that has none exactly as it was: restarting, logging,
    pinging nobody."""
    for unit in ("ghsci-watchdog.service", "ghsci-frontend-monitor.service"):
        assert "-/etc/ghsci/ops.env" in _directives(unit)["EnvironmentFile"], unit


def test_the_probe_for_a_second_host_is_never_installed_on_this_one() -> None:
    """switch.sh installs every unit in deploy/systemd/. The external probe
    exists to notice this box being down, so it must live elsewhere."""
    assert not list(_UNITS.glob("ghsci-external-probe*"))
    assert (_UNITS.parent / "external-probe" / "ghsci-external-probe.timer").is_file()


def test_the_api_watchdog_still_restarts_only_the_api() -> None:
    """Guards the split: adding the frontend monitor must not have widened what
    the watchdog is willing to restart."""
    script = (_UNITS / "ghsci-watchdog.sh").read_text()
    assert "systemctl restart ghsci-api" in script
    assert "restart nginx" not in script


def test_the_api_cannot_write_what_root_runs() -> None:
    """Root runs the releases and the deploy scripts, and trusts the lock, the
    `current` link and the `.previous-release` record beside them. The API runs as
    the user that builds a release, so its own sandbox keeps it out of all of it."""
    directives = _directives("ghsci-api.service")
    assert directives["ReadOnlyPaths"] == ["-/opt/ghsci"]
    assert directives["ReadWritePaths"] == ["-/opt/ghsci/data -/opt/ghsci/logs"]
    assert directives["InaccessiblePaths"] == ["-/var/lib/ghsci-deploy"]
    assert directives["NoNewPrivileges"] == ["yes"]
