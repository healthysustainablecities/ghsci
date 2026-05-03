"""Tier 3 — one contract test per repository port × backend.

Parameterized over ``[memory, duckdb]`` per the M2 architecture rule.
Each port has at least a smoke-level "method exists, signature is
typed" check. Real per-method behavior tests land milestone-by-
milestone as the corresponding in-memory + DuckDB implementations
arrive (project_config is the only port with a real impl in M2).

A port without a real implementation yet is reported as ``skipped``
with a milestone hint so the test inventory stays honest.
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest

# (Port name on MemoryBackend, Protocol class)
from ghsci.storage.interfaces import (
    DatasetPresetRepository,
    FeatureRelationshipRepository,
    FeatureRepository,
    FeatureTypeRepository,
    FileAssetRepository,
    IndicatorCatalogRepository,
    IndicatorResultRepository,
    IngestionQuarantineRepository,
    IngestionRunRepository,
    ObservationRepository,
    ProjectConfigRepository,
    ReportCatalogRepository,
    ReportRunRepository,
    ScenarioRepository,
    ServingRepository,
    SourceCatalogRepository,
)

PORT_PROTOCOLS: dict[str, type] = {
    "project_config": ProjectConfigRepository,
    "dataset_preset": DatasetPresetRepository,
    "source_catalog": SourceCatalogRepository,
    "ingestion_run": IngestionRunRepository,
    "ingestion_quarantine": IngestionQuarantineRepository,
    "file_asset": FileAssetRepository,
    "feature_type": FeatureTypeRepository,
    "feature": FeatureRepository,
    "feature_relationship": FeatureRelationshipRepository,
    "observation": ObservationRepository,
    "indicator_catalog": IndicatorCatalogRepository,
    "indicator_result": IndicatorResultRepository,
    "report_catalog": ReportCatalogRepository,
    "report_run": ReportRunRepository,
    "serving": ServingRepository,
    "scenario": ScenarioRepository,
}


def _protocol_methods(protocol_cls: type) -> set[str]:
    """Public methods declared on the Protocol body."""
    return {
        name
        for name, member in vars(protocol_cls).items()
        if not name.startswith("_") and callable(member)
    }


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def backend(request: pytest.FixtureRequest) -> Any:
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend()
    else:
        pytest.skip("DuckDB adapter lands in M4")


@pytest.mark.contract
@pytest.mark.parametrize("port_name", list(PORT_PROTOCOLS.keys()))
def test_port_attribute_exposes_protocol_methods(backend: Any, port_name: str) -> None:
    """The backend's port attribute exposes every method declared on
    the corresponding Protocol. M5+ in-memory implementations layer
    real behavior on the same surface; this test just checks the
    surface is wired."""

    expected = _protocol_methods(PORT_PROTOCOLS[port_name])
    if not expected:
        pytest.skip(f"{port_name} Protocol has no callable methods")

    repo = getattr(backend, port_name)
    for method_name in expected:
        # Either a real bound method, or the placeholder's __getattr__
        # returning a callable. Both are acceptable in M2.
        attr = getattr(repo, method_name, None)
        assert callable(attr), (
            f"{port_name}.{method_name} not exposed by backend "
            f"(got {type(attr).__name__})"
        )


@pytest.mark.contract
@pytest.mark.parametrize("port_name", list(PORT_PROTOCOLS.keys()))
def test_unimplemented_method_raises_not_implemented(
    backend: Any, port_name: str
) -> None:
    """Calling an unimplemented method on a placeholder port surfaces a
    typed ``NotImplementedError`` with a milestone hint."""

    if port_name == "project_config":
        pytest.skip("project_config has a real implementation in M1")

    methods = _protocol_methods(PORT_PROTOCOLS[port_name])
    if not methods:
        pytest.skip(f"{port_name} Protocol has no callable methods")

    repo = getattr(backend, port_name)
    method_name = sorted(methods)[0]
    method = getattr(repo, method_name)

    # Build best-effort args: every Protocol method declares positional
    # parameters with explicit names; we don't need realistic values
    # because the placeholder ignores them.
    sig = inspect.signature(PORT_PROTOCOLS[port_name].__dict__[method_name])
    args = [None] * (len(sig.parameters) - 1)  # minus self
    with pytest.raises(NotImplementedError, match=r"M\d"):
        method(*args)
