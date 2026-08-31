"""The edition/queue configuration surface (ADR 0007 P0 seam 6).

Two things are being pinned: that the single-machine defaults survive an empty
environment, and that `queue.backend` is a live knob rather than a reserved word —
a config field nothing reads is worse than no field, because it reads as support.
"""

from __future__ import annotations

import pytest

from ghsci.launch import run_launcher as launcher_module
from ghsci.launch.run_launcher import (
    LaunchContext,
    LocalRunLauncher,
    build_run_launcher,
    register_run_launcher,
    registered_run_launchers,
)
from ghsci.settings.deployment import DeploymentConfig

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        launcher_module, "_RUN_LAUNCHERS", dict(launcher_module._RUN_LAUNCHERS)
    )


def test_an_empty_environment_is_the_single_machine_edition() -> None:
    """The install that configures nothing must get the build that needs no
    external services — no database server, no queue, no object store."""
    deployment = DeploymentConfig()

    assert deployment.edition == "community"
    assert deployment.storage.backend == "duckdb"
    assert deployment.queue.backend == "local"
    assert deployment.storage.dsn is None


def test_the_pool_defaults_are_a_ceiling_not_an_ambition() -> None:
    """A pool bounds concurrent server connections; the failure it prevents is
    exhausting the database's `max_connections` across every replica. The default
    must not quietly consume one."""
    pool = DeploymentConfig().storage.pool

    assert pool.max_size == 10
    assert pool.min_size == 1
    assert pool.timeout_s == 30.0


def test_the_connection_knobs_are_settable_without_naming_another_edition() -> None:
    deployment = DeploymentConfig.model_validate(
        {
            "edition": "elsewhere",
            "storage": {
                "backend": "elsewhere",
                "dsn": "postgresql://u@h/db",
                "pool": {"max_size": 4},
            },
            "queue": {"backend": "elsewhere"},
        }
    )

    assert deployment.edition == "elsewhere"
    assert deployment.storage.dsn is not None
    assert deployment.storage.dsn.get_secret_value() == "postgresql://u@h/db"
    assert deployment.storage.pool.max_size == 4
    assert deployment.queue.backend == "elsewhere"


def test_local_is_registered_and_builds() -> None:
    assert "local" in registered_run_launchers()
    assert isinstance(build_run_launcher("local"), LocalRunLauncher)


def test_an_unknown_queue_backend_names_what_is_registered() -> None:
    """Resolved at startup, so a deployment pointed at a launcher that never
    registered refuses to start rather than accepting an apply and failing once
    someone is waiting on it."""
    with pytest.raises(ValueError) as excinfo:
        build_run_launcher("procrastinate")

    assert "procrastinate" in str(excinfo.value)
    assert "local" in str(excinfo.value)


def test_a_duplicate_launcher_name_is_refused() -> None:
    with pytest.raises(ValueError, match="already registered"):
        register_run_launcher("local", LocalRunLauncher)


def test_a_registered_launcher_reaches_the_launch_context() -> None:
    """Closes the loop with seam 3: the composition root binds one on app.state,
    and `LaunchContext` — which is what the workflow launcher actually consults —
    picks it up."""
    sentinel = LocalRunLauncher()
    register_run_launcher("elsewhere", lambda: sentinel)

    class _State:
        run_launcher = build_run_launcher("elsewhere")

    assert LaunchContext.from_app_state(_State()).launcher() is sentinel
