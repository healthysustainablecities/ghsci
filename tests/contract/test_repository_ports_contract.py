"""Tier 3 — one contract test per repository port × backend.

Parameterized over ``[memory, duckdb]`` per the M2 architecture rule.
The 16 v1 repository ports split into two tiers per
``02_DATABASE_ARCHITECTURE.md``:

- **Global tier** (1 port): ``project_config`` — projects +
  project_config_snapshot live in the global DB.
- **Per-project tier** (15 ports): ``catalog.*`` / ``curated.*`` /
  ``serving.*`` — one DB per project; the storage manager hands out
  a project-scoped handle.

Each port has at least a smoke-level "method exists, signature is
typed" check. Real per-method behavior tests land milestone-by-
milestone as the corresponding in-memory + DuckDB implementations
arrive (project_config is the only port with a real impl in M2).
"""

from __future__ import annotations

import inspect
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.ids import ProjectId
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

GLOBAL_PORT_PROTOCOLS: dict[str, type] = {
    "project_config": ProjectConfigRepository,
}

PROJECT_PORT_PROTOCOLS: dict[str, type] = {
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
def global_backend(request: pytest.FixtureRequest) -> Any:
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend()
    else:
        pytest.skip("DuckDB adapter lands in M4")


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(request: pytest.FixtureRequest) -> Any:
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(ProjectId(uuid4()))
    else:
        pytest.skip("DuckDB adapter lands in M4")


@pytest.mark.contract
@pytest.mark.parametrize("port_name", list(GLOBAL_PORT_PROTOCOLS.keys()))
def test_global_port_attribute_exposes_protocol_methods(
    global_backend: Any, port_name: str
) -> None:
    expected = _protocol_methods(GLOBAL_PORT_PROTOCOLS[port_name])
    if not expected:
        pytest.skip(f"{port_name} Protocol has no callable methods")
    repo = getattr(global_backend, port_name)
    for method_name in expected:
        attr = getattr(repo, method_name, None)
        assert callable(attr), (
            f"{port_name}.{method_name} not exposed by global backend "
            f"(got {type(attr).__name__})"
        )


@pytest.mark.contract
@pytest.mark.parametrize("port_name", list(PROJECT_PORT_PROTOCOLS.keys()))
def test_project_port_attribute_exposes_protocol_methods(
    project_backend: Any, port_name: str
) -> None:
    """Per-project ports are exposed on the project-scoped backend
    handle (``StorageManager.open_project_backend(project_id)``)."""

    expected = _protocol_methods(PROJECT_PORT_PROTOCOLS[port_name])
    if not expected:
        pytest.skip(f"{port_name} Protocol has no callable methods")
    repo = getattr(project_backend, port_name)
    for method_name in expected:
        attr = getattr(repo, method_name, None)
        assert callable(attr), (
            f"{port_name}.{method_name} not exposed by project backend "
            f"(got {type(attr).__name__})"
        )


@pytest.mark.contract
@pytest.mark.parametrize("port_name", list(PROJECT_PORT_PROTOCOLS.keys()))
def test_unimplemented_method_raises_not_implemented(
    project_backend: Any, port_name: str
) -> None:
    """Calling an unimplemented method on a placeholder port surfaces a
    typed ``NotImplementedError`` with a milestone hint."""

    methods = _protocol_methods(PROJECT_PORT_PROTOCOLS[port_name])
    if not methods:
        pytest.skip(f"{port_name} Protocol has no callable methods")

    repo = getattr(project_backend, port_name)
    method_name = sorted(methods)[0]
    method = getattr(repo, method_name)

    sig = inspect.signature(PROJECT_PORT_PROTOCOLS[port_name].__dict__[method_name])
    args = [None] * (len(sig.parameters) - 1)  # minus self
    with pytest.raises(NotImplementedError, match=r"M\d"):
        method(*args)
