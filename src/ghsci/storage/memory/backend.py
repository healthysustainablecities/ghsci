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

The ``MemoryBackend`` class below exposes the *global* tier; calling
``open_project_backend(project_id)`` returns a per-project handle
(``MemoryProjectBackend``) with the canonical-state ports.
"""

from __future__ import annotations

from typing import Any

from ghsci.storage.ids import ProjectId
from ghsci.storage.memory.project_config import InMemoryProjectConfigRepository


class _PortPlaceholder:
    """Typed placeholder that mimics a repository's method surface.

    Method calls raise ``NotImplementedError`` with a milestone hint so
    the contract suite has a stable error shape to assert on.
    """

    _milestone: str = "M4 (DuckDB adapter) / per-port memory impl in M5+"

    def __init__(self, port_name: str) -> None:
        self._port_name = port_name

    def __getattr__(self, method: str) -> Any:
        port = self._port_name

        def _not_implemented(*args: Any, **kwargs: Any) -> Any:
            raise NotImplementedError(
                f"{port}.{method} is unimplemented in MemoryBackend. "
                f"M2 ships the typed Protocol shape; "
                f"{self._milestone}."
            )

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
        self.dataset_preset: Any = _PortPlaceholder("DatasetPresetRepository")
        self.source_catalog: Any = _PortPlaceholder("SourceCatalogRepository")
        self.ingestion_run: Any = _PortPlaceholder("IngestionRunRepository")
        self.ingestion_quarantine: Any = _PortPlaceholder(
            "IngestionQuarantineRepository"
        )
        self.file_asset: Any = _PortPlaceholder("FileAssetRepository")
        self.feature_type: Any = _PortPlaceholder("FeatureTypeRepository")
        self.feature: Any = _PortPlaceholder("FeatureRepository")
        self.feature_relationship: Any = _PortPlaceholder(
            "FeatureRelationshipRepository"
        )
        self.observation: Any = _PortPlaceholder("ObservationRepository")
        self.indicator_catalog: Any = _PortPlaceholder("IndicatorCatalogRepository")
        self.indicator_result: Any = _PortPlaceholder("IndicatorResultRepository")
        self.report_catalog: Any = _PortPlaceholder("ReportCatalogRepository")
        self.report_run: Any = _PortPlaceholder("ReportRunRepository")
        self.serving: Any = _PortPlaceholder("ServingRepository")
        self.scenario: Any = _PortPlaceholder("ScenarioRepository")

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

    def open_project_backend(self, project_id: ProjectId) -> MemoryProjectBackend:
        """Return a project-scoped backend.

        M2 returns a fresh ``MemoryProjectBackend`` per call. The
        DuckDB adapter (M4) caches one handle per ``project_id`` and
        enforces single-writer semantics there.
        """

        return MemoryProjectBackend(project_id)

    @classmethod
    def port_names(cls) -> tuple[str, ...]:
        """v1 global port inventory."""
        return _GLOBAL_PORT_NAMES
