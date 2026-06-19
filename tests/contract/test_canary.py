"""Tier 3 canary — proves the repository-contract harness parameterizes
over backends.

Real Tier 3 tests (per `15_TESTING.md` "Tier 3: Repository contract
tests" and `03_STORAGE_ABSTRACTION.md`) exercise every repository
port's contract against both backends. M2 ships the port shapes; M4
ships the DuckDB adapter; this canary just verifies the harness wires
correctly so subsequent milestones can drop in real tests without
plumbing work.
"""

from __future__ import annotations

from typing import Any

import pytest


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def backend(request: pytest.FixtureRequest, tmp_path: Any) -> Any:
    """Parameterized backend fixture used by Tier 3 canary tests."""
    kind: str = request.param
    if kind == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend()
    elif kind == "duckdb":
        from ghsci.settings import DeploymentConfig
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        b = DuckdbBackend(deployment)
        try:
            yield b
        finally:
            b.close()
    else:  # pragma: no cover
        raise AssertionError(f"unknown backend: {kind}")


@pytest.mark.contract
def test_contract_harness_parameterizes_over_backend(backend: Any) -> None:
    """Trivial pass — proves the parameterized backend fixture works."""
    assert backend is not None


@pytest.mark.contract
def test_global_backend_exposes_global_ports() -> None:
    """``MemoryBackend`` (global tier) exposes the global v1 port
    inventory per ``02_DATABASE_ARCHITECTURE.md``. Adding a global
    port without updating the inventory fails this test."""

    from uuid import uuid4

    from ghsci.storage.ids import ProjectId
    from ghsci.storage.memory import MemoryBackend

    expected = set(MemoryBackend.port_names())
    backend = MemoryBackend()
    actual = {name for name in dir(backend) if not name.startswith("_")}
    # Backend-level orchestration methods (not ports) are allowed alongside them.
    actual -= {
        "port_names",
        "open_project_backend",
        "close_project_backend",
        "open_apply_atomic",
        "delete_project",
        "reset_project",
        "delete_all_projects",
        "delete_indicator_results",
        "delete_all_indicator_results",
        "unit_of_work",
    }
    assert actual == expected, (
        f"global port surface drift; "
        f"missing={expected - actual} extra={actual - expected}"
    )

    # Smoke-test open_project_backend.
    project_backend = backend.open_project_backend(ProjectId(uuid4()))
    assert project_backend is not None


@pytest.mark.contract
def test_project_backend_exposes_per_project_ports() -> None:
    """``MemoryProjectBackend`` exposes the 15 per-project ports."""

    from uuid import uuid4

    from ghsci.storage.ids import ProjectId
    from ghsci.storage.memory import MemoryBackend, MemoryProjectBackend

    expected = set(MemoryProjectBackend.port_names())
    backend = MemoryBackend().open_project_backend(ProjectId(uuid4()))
    actual = {
        name
        for name in dir(backend)
        if not name.startswith("_")
        and name
        not in {
            "port_names",
            "project_id",
            "apply_curated_write_batch",
            "unit_of_work",
        }
    }
    assert actual == expected, (
        f"per-project port surface drift; "
        f"missing={expected - actual} extra={actual - expected}"
    )


@pytest.mark.contract
def test_all_per_project_ports_real() -> None:
    """As of M4 slice 7, every per-project port has a real
    implementation. The backend exposes callable, returning methods
    rather than NotImplementedError stubs."""

    from uuid import uuid4

    from ghsci.storage.ids import ProjectId
    from ghsci.storage.memory import MemoryBackend, MemoryProjectBackend

    project_backend = MemoryBackend().open_project_backend(ProjectId(uuid4()))
    # No placeholders should remain.
    for port_name in MemoryProjectBackend.port_names():
        port = getattr(project_backend, port_name)
        assert type(port).__name__.startswith(("InMemory", "Duckdb")), (
            f"port {port_name!r} is not backed by a real adapter "
            f"(got {type(port).__name__})"
        )

    # Smoke-test a couple to prove they actually run.
    assert project_backend.indicator_catalog.list_active() == []
    assert project_backend.report_catalog.list_active() == []
