"""Tier 3 — per-port × per-method × per-backend contract harness.

Parameterized over ``[memory, duckdb]`` per the M2 architecture rule.
The 16 v1 repository ports split into two tiers per
``02_DATABASE_ARCHITECTURE.md``:

- **Global tier** (1 port): ``project_config`` — projects +
  project_config_snapshot live in the global DB.
- **Per-project tier** (15 ports): ``catalog.*`` / ``curated.*`` /
  ``serving.*`` — one DB per project; the storage manager hands out
  a project-scoped handle.

Every Protocol method is asserted twice:

1. **Surface check** — the backend exposes the method as a callable
   bound attribute. (Made meaningful by ``_PortPlaceholder`` raising
   ``AttributeError`` for unknown names; a Protocol method dropped
   from the placeholder fails this test.)
2. **Behavioral check** — calling the placeholder method raises
   ``NotImplementedError`` with the expected milestone-hint pattern.

When real per-port implementations land (M5+), this harness stays in
place and per-port behavior tests are added alongside.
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


def _protocol_methods(protocol_cls: type) -> list[str]:
    """Sorted public methods declared on the Protocol body."""
    return sorted(
        name
        for name, member in vars(protocol_cls).items()
        if not name.startswith("_") and callable(member)
    )


def _per_method_params(
    port_table: dict[str, type],
) -> list[tuple[str, str]]:
    """Cartesian product of (port_name, method_name) for parametrize."""
    return [
        (port_name, method_name)
        for port_name, protocol in port_table.items()
        for method_name in _protocol_methods(protocol)
    ]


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


# --- Surface checks (one assertion per Protocol method) -------------


@pytest.mark.contract
@pytest.mark.parametrize(
    "port_name,method_name", _per_method_params(GLOBAL_PORT_PROTOCOLS)
)
def test_global_port_method_is_exposed(
    global_backend: Any, port_name: str, method_name: str
) -> None:
    repo = getattr(global_backend, port_name)
    attr = getattr(repo, method_name)
    assert callable(attr)


@pytest.mark.contract
@pytest.mark.parametrize(
    "port_name,method_name", _per_method_params(PROJECT_PORT_PROTOCOLS)
)
def test_project_port_method_is_exposed(
    project_backend: Any, port_name: str, method_name: str
) -> None:
    """Each Protocol method appears as a callable on the project handle.

    ``_PortPlaceholder`` raises ``AttributeError`` for names not on the
    Protocol, so this catches drift in either direction.
    """

    repo = getattr(project_backend, port_name)
    attr = getattr(repo, method_name)
    assert callable(attr)


@pytest.mark.contract
def test_placeholder_rejects_undeclared_method_names() -> None:
    """A name not on the Protocol must raise ``AttributeError``.

    The earlier ``__getattr__``-based placeholder returned a callable
    for any name, making the surface check above tautological.
    """

    from ghsci.storage.memory import MemoryBackend

    repo = MemoryBackend().open_project_backend(ProjectId(uuid4())).feature
    with pytest.raises(AttributeError):
        repo.completely_made_up_method_xyz  # noqa: B018 — explicit attribute access


# --- Behavioral checks (placeholder methods raise NotImplementedError)


# Ports with real M4+ implementations are excluded from the
# unimplemented-method matrix. Updated as M4+ slices land real
# per-port adapters; eventually empty when M4 is complete.
_REAL_PROJECT_PORTS = {
    "dataset_preset",
    "source_catalog",
    "file_asset",
    "feature_type",
    "ingestion_run",
    "ingestion_quarantine",
    "feature",
    "observation",
    "feature_relationship",
    "scenario",
}


@pytest.mark.contract
@pytest.mark.parametrize(
    "port_name,method_name",
    [
        (p, m)
        for p, m in _per_method_params(PROJECT_PORT_PROTOCOLS)
        if p not in _REAL_PROJECT_PORTS
    ],
)
def test_project_port_unimplemented_method_raises(
    project_backend: Any, port_name: str, method_name: str
) -> None:
    """Calling a *placeholder* method raises ``NotImplementedError`` with
    the milestone hint."""

    repo = getattr(project_backend, port_name)
    method = getattr(repo, method_name)

    sig = inspect.signature(PROJECT_PORT_PROTOCOLS[port_name].__dict__[method_name])
    args = [None] * (len(sig.parameters) - 1)  # minus self
    with pytest.raises(NotImplementedError, match=r"M\d"):
        method(*args)
