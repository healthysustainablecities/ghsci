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
def backend(request: pytest.FixtureRequest) -> Any:
    """Parameterized backend fixture used by all Tier 3 contract tests.

    M0 yields the bare backend kind name; M2 yields a fully-instantiated
    StorageManager session; M4 wires the DuckDB adapter so contract
    tests run against both backends.
    """
    kind: str = request.param
    if kind == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend()
    elif kind == "duckdb":
        # M0: DuckDB adapter does not exist yet; skip until M4.
        # Tests that require a real backend filter on this skip.
        pytest.skip("DuckDB adapter lands in M4")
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
    # ``port_names``, ``open_project_backend`` are allowed alongside ports.
    actual -= {"port_names", "open_project_backend"}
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
        if not name.startswith("_") and name not in {"port_names", "project_id"}
    }
    assert actual == expected, (
        f"per-project port surface drift; "
        f"missing={expected - actual} extra={actual - expected}"
    )


@pytest.mark.contract
def test_unimplemented_ports_raise_with_milestone_hint() -> None:
    """Until per-port memory impls land (M5+/M4 for DuckDB), placeholder
    methods raise NotImplementedError with a clear milestone hint."""

    from uuid import uuid4

    from ghsci.storage.ids import ProjectId
    from ghsci.storage.memory import MemoryBackend

    project_backend = MemoryBackend().open_project_backend(ProjectId(uuid4()))
    # ``feature_relationship`` is still a placeholder until M4 slice 5
    # lands the closure-table maintenance algorithm. Update this
    # assertion to point at any remaining placeholder when slice 5
    # promotes feature_relationship.
    with pytest.raises(NotImplementedError, match=r"M\d"):
        project_backend.feature_relationship.list_children_of(
            None, relationship_kind="spatial_containment"
        )
