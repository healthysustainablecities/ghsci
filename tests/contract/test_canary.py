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
    """The MemoryBackend stub declares all 14 v1 repository ports per
    `03_STORAGE_ABSTRACTION.md`. Adding a port to the architecture
    without adding it here is a coherence break that this test catches."""
    from ghsci.storage.memory import MemoryBackend

    expected_ports = {
        "project_config",
        "dataset_preset",
        "source_catalog",
        "ingestion_run",
        "ingestion_quarantine",
        "file_asset",
        "feature",
        "feature_relationship",
        "observation",
        "indicator_catalog",
        "indicator_result",
        "report_catalog",
        "report_run",
        "serving",
        "scenario",
    }
    backend = MemoryBackend()
    actual_ports = {name for name in dir(backend) if not name.startswith("_")}
    missing = expected_ports - actual_ports
    extra = actual_ports - expected_ports
    assert not missing, f"missing repository ports: {missing}"
    assert not extra, f"unexpected repository ports: {extra}"


@pytest.mark.contract
def test_memory_backend_methods_raise_not_implemented_in_m0() -> None:
    """Until M2 lands port shapes and M4 lands real implementations,
    every method on every repository raises NotImplementedError with
    a milestone hint."""
    from ghsci.storage.memory import MemoryBackend

    backend = MemoryBackend()
    with pytest.raises(NotImplementedError, match=r"M\d"):
        # Any method on any port should raise NotImplementedError.
        backend.feature.list_current_features()
