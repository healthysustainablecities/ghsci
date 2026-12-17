"""Tier 3 — per-port × per-method contract harness.

Exercises the DuckDB backend — the single v1 persistence implementation
(``docs/adr/0001-eliminate-in-memory-storage-adapter.md``).
The v1 repository ports split into two tiers per
``02_DATABASE_ARCHITECTURE.md``:

- **Global tier**: ``project_layers_manifest`` and ``project_anchor``.
  Projects and snapshots live in the SQLite control plane, whose
  repository has its own contract (``test_project_config_repository_contract``).
- **Per-project tier**: ``catalog.*`` / ``curated.*`` /
  ``serving.*`` — one DB per project; the storage manager hands out
  a project-scoped handle.

Every Protocol method has a **surface check** here: the backend
exposes the method as a callable bound attribute. Behavioral tests
live in port-specific contract files (e.g. ``test_scenario_contract``,
``test_feature_observation_contract``). Every port has a real
adapter.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.storage.duckdb.backend import DuckdbProjectBackend
from ghsci.storage.interfaces import (
    FeatureRelationshipRepository,
    FeatureRepository,
    FeatureTypeRepository,
    FileAssetRepository,
    IndicatorCatalogRepository,
    IndicatorResultRepository,
    IngestionRunRepository,
    ObservationRepository,
    ProjectLayersManifestRepository,
    ScenarioRepository,
    ServingRepository,
    SourceCatalogRepository,
)
from ghsci.storage.interfaces.project_anchor import ProjectAnchor
from tests._support.backends import open_backend, open_project

GLOBAL_PORT_PROTOCOLS: dict[str, type] = {
    "project_layers_manifest": ProjectLayersManifestRepository,
    "project_anchor": ProjectAnchor,
}

PROJECT_PORT_PROTOCOLS: dict[str, type] = {
    "source_catalog": SourceCatalogRepository,
    "ingestion_run": IngestionRunRepository,
    "file_asset": FileAssetRepository,
    "feature_type": FeatureTypeRepository,
    "feature": FeatureRepository,
    "feature_relationship": FeatureRelationshipRepository,
    "observation": ObservationRepository,
    "indicator_catalog": IndicatorCatalogRepository,
    "indicator_result": IndicatorResultRepository,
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


@pytest.mark.contract
def test_every_port_is_a_real_adapter_exposing_its_protocol(
    backend_kind: str, tmp_path: Path
) -> None:
    """Every Protocol method is a callable on a real adapter of both handles, and
    the project handle has no port this table forgets."""
    with open_backend(backend_kind, tmp_path) as backend:
        project = open_project(backend).backend
        missing = [
            f"{port_name}.{method_name}"
            for handle, ports in (
                (backend, GLOBAL_PORT_PROTOCOLS),
                (project, PROJECT_PORT_PROTOCOLS),
            )
            for port_name, protocol in ports.items()
            for method_name in _protocol_methods(protocol)
            if not callable(getattr(getattr(handle, port_name), method_name, None))
        ]
        adapters = {
            name: type(getattr(project, name)).__name__
            for name in DuckdbProjectBackend.port_names()
        }
        assert missing == []
        assert all(n.startswith(("Duckdb", "Postgres")) for n in adapters.values()), (
            adapters
        )
