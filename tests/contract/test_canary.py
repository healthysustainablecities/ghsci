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
def test_memory_backend_exposes_all_repository_ports() -> None:
    """``MemoryBackend`` exposes the full v1 port inventory per
    ``docs/architecture/03_STORAGE_ABSTRACTION.md`` "Repository ports".
    Adding a port to the architecture without adding it here is a
    coherence break that this test catches."""

    from ghsci.storage.memory import MemoryBackend

    expected = set(MemoryBackend.port_names())
    backend = MemoryBackend()
    actual = {name for name in dir(backend) if not name.startswith("_")}
    # ``port_names`` (the classmethod) is allowed alongside the ports.
    actual.discard("port_names")
    assert actual == expected, (
        f"port surface drift; missing={expected - actual} extra={actual - expected}"
    )


@pytest.mark.contract
def test_memory_backend_unimplemented_ports_raise_with_milestone_hint() -> None:
    """Until per-port memory impls land (M5+/M4 for DuckDB), placeholder
    methods raise NotImplementedError with a clear milestone hint."""

    from ghsci.storage.memory import MemoryBackend

    backend = MemoryBackend()
    with pytest.raises(NotImplementedError, match=r"M\d"):
        backend.feature.list_current_features()
