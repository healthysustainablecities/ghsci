"""In-memory backend handles.

The architecture (``02_DATABASE_ARCHITECTURE.md`` and
``03_STORAGE_ABSTRACTION.md``) splits the v1 storage surface into
two tiers:

- **Global tier** — projects, project_config_snapshot, runs, tasks.
  One instance per process.
- **Per-project tier** — every ``catalog.*`` / ``curated.*`` /
  ``serving.*`` table lives in its own per-project DB file. The
  storage manager hands out a project-scoped handle keyed by
  ``project_id``.

In M2 both tiers share the same in-memory bookkeeping (the placeholder
ports raise ``NotImplementedError`` either way). M4 wires the DuckDB
adapter and creates one DuckDB file per project under
``data/projects/<project_id>/project.duckdb``.

Placeholder ports are *type-aware*: each placeholder is built from a
specific Protocol class, exposes exactly that Protocol's methods, and
raises ``AttributeError`` for any name not declared on the Protocol.
This means the contract-test suite cannot drift away from the Protocol
surface without failing.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ghsci.storage.ids import ProjectId
from ghsci.storage.memory.dataset_preset import InMemoryDatasetPresetRepository
from ghsci.storage.memory.feature import InMemoryFeatureRepository
from ghsci.storage.memory.feature_relationship import (
    InMemoryFeatureRelationshipRepository,
)
from ghsci.storage.memory.feature_type import InMemoryFeatureTypeRepository
from ghsci.storage.memory.file_asset import InMemoryFileAssetRepository
from ghsci.storage.memory.indicator_catalog import (
    InMemoryIndicatorCatalogRepository,
)
from ghsci.storage.memory.indicator_result import InMemoryIndicatorResultRepository
from ghsci.storage.memory.ingestion_quarantine import (
    InMemoryIngestionQuarantineRepository,
)
from ghsci.storage.memory.ingestion_run import InMemoryIngestionRunRepository
from ghsci.storage.memory.observation import InMemoryObservationRepository
from ghsci.storage.memory.project_config import InMemoryProjectConfigRepository
from ghsci.storage.memory.report import (
    InMemoryReportCatalogRepository,
    InMemoryReportRunRepository,
)
from ghsci.storage.memory.scenario import InMemoryScenarioRepository
from ghsci.storage.memory.serving import InMemoryServingRepository
from ghsci.storage.memory.source_catalog import InMemorySourceCatalogRepository


def _protocol_methods(protocol_cls: type) -> tuple[str, ...]:
    """Public callable members declared on the Protocol body."""
    return tuple(
        sorted(
            name
            for name, member in vars(protocol_cls).items()
            if not name.startswith("_") and callable(member)
        )
    )


class _PortPlaceholder:
    """Type-aware placeholder for one repository port.

    Built from a Protocol class; pre-populates one bound-method
    attribute per Protocol method. Each method raises
    ``NotImplementedError`` with a milestone hint. Access to a name
    that isn't declared on the Protocol raises ``AttributeError`` —
    the architecture's source of truth for the surface is the
    Protocol, not the placeholder.
    """

    _milestone: str = "M4 (DuckDB adapter) / per-port memory impl in M5+"

    def __init__(self, protocol_cls: type) -> None:
        self._port_name: str = protocol_cls.__name__
        self._methods: tuple[str, ...] = _protocol_methods(protocol_cls)
        for method_name in self._methods:
            setattr(self, method_name, self._make_method(method_name))

    def _make_method(self, method_name: str) -> Callable[..., Any]:
        port = self._port_name
        milestone = self._milestone

        def _not_implemented(*args: Any, **kwargs: Any) -> Any:
            raise NotImplementedError(
                f"{port}.{method_name} is unimplemented in MemoryBackend. "
                f"M2 ships the typed Protocol shape; {milestone}."
            )

        _not_implemented.__name__ = method_name
        return _not_implemented


# Per-project ports listed in 03_STORAGE_ABSTRACTION.md "Repository
# ports". These all live behind the per-project backend handle.
_PROJECT_PORT_NAMES: tuple[str, ...] = (
    "dataset_preset",
    "source_catalog",
    "ingestion_run",
    "ingestion_quarantine",
    "file_asset",
    "feature_type",
    "feature",
    "feature_relationship",
    "observation",
    "indicator_catalog",
    "indicator_result",
    "report_catalog",
    "report_run",
    "serving",
    "scenario",
)

_GLOBAL_PORT_NAMES: tuple[str, ...] = ("project_config",)


class MemoryProjectBackend:
    """Per-project in-memory handle.

    M2 ships only typed placeholders; per-port memory implementations
    arrive in M5+.
    """

    def __init__(self, project_id: ProjectId) -> None:
        self.project_id: ProjectId = project_id
        self.dataset_preset: Any = InMemoryDatasetPresetRepository()
        self.source_catalog: Any = InMemorySourceCatalogRepository()
        self.ingestion_run: Any = InMemoryIngestionRunRepository()
        self.ingestion_quarantine: Any = InMemoryIngestionQuarantineRepository()
        self.file_asset: Any = InMemoryFileAssetRepository()
        self.feature_type: Any = InMemoryFeatureTypeRepository()
        self.scenario: Any = InMemoryScenarioRepository()
        # Feature/Observation/FeatureRelationship overlay reads need
        # ScenarioRepository; pass it in so scenario_id reads work.
        self.feature: Any = InMemoryFeatureRepository(self.scenario)
        self.feature_relationship: Any = InMemoryFeatureRelationshipRepository()
        self.feature_relationship._bind_scenarios(self.scenario)  # noqa: SLF001
        self.observation: Any = InMemoryObservationRepository(self.scenario)
        self.indicator_catalog: Any = InMemoryIndicatorCatalogRepository()
        self.indicator_result: Any = InMemoryIndicatorResultRepository(self.scenario)
        self.report_catalog: Any = InMemoryReportCatalogRepository()
        self.report_run: Any = InMemoryReportRunRepository()
        self.serving: Any = InMemoryServingRepository(
            feature_repo=self.feature,
            observation_repo=self.observation,
            indicator_result_repo=self.indicator_result,
        )

    @classmethod
    def port_names(cls) -> tuple[str, ...]:
        """v1 per-project port inventory."""
        return _PROJECT_PORT_NAMES


class MemoryBackend:
    """Global-tier in-memory handle.

    Exposes the global ports (``project_config``) directly and hands
    out per-project ports via ``open_project_backend(project_id)``.
    """

    def __init__(self) -> None:
        self.project_config: Any = InMemoryProjectConfigRepository()
        self._project_backends: dict[ProjectId, MemoryProjectBackend] = {}

    def open_project_backend(self, project_id: ProjectId) -> MemoryProjectBackend:
        """Return a project-scoped backend.

        Cached per ``project_id`` to mirror the DuckDB adapter's
        single-writer-per-project semantics. Multiple calls with the
        same ``project_id`` return the same instance, so writes from
        one call are visible to subsequent calls.
        """

        cached = self._project_backends.get(project_id)
        if cached is not None:
            return cached
        backend = MemoryProjectBackend(project_id)
        self._project_backends[project_id] = backend
        return backend

    @classmethod
    def port_names(cls) -> tuple[str, ...]:
        """v1 global port inventory."""
        return _GLOBAL_PORT_NAMES
