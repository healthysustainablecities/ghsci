"""MemoryBackend stub — placeholder repository classes for the v2 ports.

In M0 every method raises ``NotImplementedError``. The contract test
harness uses these stubs to parameterize over backend without forcing
any real method implementations to land yet.

The 14 v2 repository ports are listed in
``docs/architecture/03_STORAGE_ABSTRACTION.md`` "Repository ports".
Each gets a placeholder class here. M2 replaces these with Pydantic-
typed method signatures matching the Protocols defined in
``src/ghsci/storage/interfaces/``. M4 fills in real method bodies.

Usage from tests::

    backend = MemoryBackend()
    feature_repo = backend.feature  # raises NotImplementedError on use

The contract suite (``tests/contract/``) imports this stub and
parameterizes every test over ``[duckdb, memory]``; in M0, every
``memory`` test asserts ``NotImplementedError`` is raised — proving
the harness wires correctly. M2+ tests assert actual behavior.
"""

from __future__ import annotations

from typing import Any

from ghsci.storage.memory.project_config import InMemoryProjectConfigRepository


class _StubRepository:
    """Base class for stub repository placeholders.

    Any attribute access returns a callable that raises
    ``NotImplementedError`` with a milestone hint, so contract tests
    can call any method on any repository and get a clear error.
    """

    _milestone: str = "M2 (port shapes) / M4 (real implementations)"

    def __getattr__(self, name: str) -> Any:
        cls = self.__class__.__name__

        def _not_implemented(*args: Any, **kwargs: Any) -> Any:
            raise NotImplementedError(
                f"{cls}.{name} ships in {self._milestone}. "
                f"This is the M0 MemoryBackend stub; method shapes "
                f"land in M2, real implementations in M4."
            )

        return _not_implemented


class DatasetPresetRepository(_StubRepository):
    """Read-only Layer A catalog of selectable presets."""


class SourceCatalogRepository(_StubRepository):
    """Per-project ``catalog.data_source`` (registered sources)."""


class IngestionRunRepository(_StubRepository):
    """``catalog.ingestion_run`` lifecycle."""


class IngestionQuarantineRepository(_StubRepository):
    """``catalog.ingestion_quarantine`` reads (replay; per-run summaries)."""


class FileAssetRepository(_StubRepository):
    """``catalog.file_asset`` (Raw, Standardized, materialization, report)."""


class FeatureRepository(_StubRepository):
    """``curated.feature``."""


class FeatureRelationshipRepository(_StubRepository):
    """``curated.feature_relationship`` + closure (3 v1 kinds)."""


class ObservationRepository(_StubRepository):
    """``curated.observation``."""


class IndicatorCatalogRepository(_StubRepository):
    """``curated.indicator_definition`` / ``_input`` / ``_dependency``."""


class IndicatorResultRepository(_StubRepository):
    """``curated.indicator_result_set`` + ``curated.indicator_result``."""


class ReportCatalogRepository(_StubRepository):
    """``curated.report_definition`` (synced from ``@report`` registry)."""


class ReportRunRepository(_StubRepository):
    """``curated.report_run`` lifecycle and lookups."""


class ServingRepository(_StubRepository):
    """Read-only access over ``serving.*`` views."""


class ScenarioRepository(_StubRepository):
    """``catalog.scenario`` CRUD + ``curated.scenario_delta`` append-only."""


class MemoryBackend:
    """In-memory storage backend stub.

    Each repository accessor returns a stub instance. Methods on those
    stubs raise ``NotImplementedError`` until M2/M4 land.

    The class exists in M0 so:

    1. Contract tests can import and parameterize over backend.
    2. Lint rules can enforce that domain code goes through repository
       interfaces rather than reaching into the storage layer directly.
    3. Future milestones replace these placeholder classes with
       Pydantic-typed protocol-conforming implementations without
       breaking any test that already depends on the public surface.
    """

    def __init__(self) -> None:
        self.project_config = InMemoryProjectConfigRepository()
        self.dataset_preset = DatasetPresetRepository()
        self.source_catalog = SourceCatalogRepository()
        self.ingestion_run = IngestionRunRepository()
        self.ingestion_quarantine = IngestionQuarantineRepository()
        self.file_asset = FileAssetRepository()
        self.feature = FeatureRepository()
        self.feature_relationship = FeatureRelationshipRepository()
        self.observation = ObservationRepository()
        self.indicator_catalog = IndicatorCatalogRepository()
        self.indicator_result = IndicatorResultRepository()
        self.report_catalog = ReportCatalogRepository()
        self.report_run = ReportRunRepository()
        self.serving = ServingRepository()
        self.scenario = ScenarioRepository()
