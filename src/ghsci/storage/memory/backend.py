"""In-memory backend handle.

The 14 v1 repository ports are listed in
``docs/architecture/03_STORAGE_ABSTRACTION.md``. M2 declares the typed
Protocols (under ``ghsci.storage.interfaces``); M4 ships real DuckDB
implementations.

In M2 the in-memory backend wires:

- ``ProjectConfigRepository`` → real ``InMemoryProjectConfigRepository``
  (used by the API + the M1 acceptance check).
- Every other port → a typed placeholder that conforms to the Protocol
  signature but raises ``NotImplementedError`` on every call. This lets
  contract tests parameterize over ``[memory, duckdb]`` and skip-not-
  applicable rather than fail-import.

Real in-memory implementations land per-port as the orchestrator (M6)
and the indicator pipeline (M5) need them.
"""

from __future__ import annotations

from typing import Any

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


# v1 repository ports per docs/architecture/03_STORAGE_ABSTRACTION.md
# "Repository ports" — kept in sync with the Protocols under
# ``ghsci.storage.interfaces``.
_PORT_NAMES: tuple[str, ...] = (
    "project_config",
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


class MemoryBackend:
    """Backend handle exposing all v1 repository ports.

    ``project_config`` ships a real implementation (M1). Every other
    attribute is a typed placeholder that conforms to the Protocol
    surface but raises ``NotImplementedError`` on use until per-port
    memory implementations land in M5+.
    """

    def __init__(self) -> None:
        self.project_config: Any = InMemoryProjectConfigRepository()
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
        """The v1 port inventory; coherence-tested against the Protocols."""
        return _PORT_NAMES
