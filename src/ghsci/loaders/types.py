"""Loader IDL types.

Per ``docs/architecture/05_DATA_PIPELINE.md`` "Loader contract" + the
zone definitions in the same doc. Every loader step returns one of
these typed values; the loader DAG runner consumes them.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
    ScenarioId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite


class RawAsset(BaseModel):
    """Output of a loader's ``raw_fetch`` step.

    Per ``05_DATA_PIPELINE.md`` "Raw": every Raw asset is content-
    addressed by ``content_sha256``. The loader landing zone path is
    ``projects/<project>/data/raw/<source_id>/<sha256-prefix>/<original_name>``;
    re-fetching identical content is a no-op.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: Path
    content_sha256: str
    source_id: DataSourceId
    ingestion_run_id: IngestionRunId
    original_name: str
    metadata_json: dict[str, Any] = {}


class StandardizedAsset(BaseModel):
    """Output of a loader's ``standardize_*`` step.

    Conforms to one of the per-data-family Standardized contracts
    (``raster_v1``, ``vector_v1``, ``network_v1``, ``tabular_v1``,
    ``gtfs_v1``). The CRS is canonical EPSG:4326 except for rasters
    that retain their source CRS for efficiency (recorded in
    ``metadata_json.crs``).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: Path
    contract: str  # raster_v1 / vector_v1 / network_v1 / tabular_v1 / gtfs_v1
    source_id: DataSourceId
    ingestion_run_id: IngestionRunId
    metadata_json: dict[str, Any] = {}


class CuratedWriteBatch(BaseModel):
    """Output of a loader's ``to_curated`` / ``derive_*`` step.

    Carries features, observations, and relationships that must be
    written **atomically** to ``curated.*``. Per
    ``05_DATA_PIPELINE.md`` "CuratedWriteBatch with relationships":
    grid_cell features and their containment relationships to the
    parent region land in one batch so the closure table stays
    consistent with the base rows.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    features: list[FeatureWrite] = []
    observations: list[ObservationWrite] = []
    relationships: list[RelationshipWrite] = []


class LoaderContext(BaseModel):
    """Context passed to every loader step.

    Carries identity (project, source, ingestion run, scenario,
    config snapshot), filesystem scratch paths, and resolved typed
    parameters. Loaders read this; they never reach into the storage
    manager directly. (Repository writes happen via the loader DAG
    runner, not the loader itself.)
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: ProjectId
    source_id: DataSourceId
    ingestion_run_id: IngestionRunId
    config_snapshot_id: ConfigSnapshotId
    scenario_id: ScenarioId | None = None

    # Filesystem scratch paths. ``raw_dir`` is content-addressed
    # (sha256-prefixed); ``standardized_dir`` holds the
    # Standardized-zone artifacts.
    raw_dir: Path
    standardized_dir: Path
    work_dir: Path

    # Resolved loader parameters (Pydantic model dump from the
    # ``ProjectConfig.sources.<slot>.params`` after preset merging).
    params: dict[str, Any] = {}

    # Wall-clock at run start; loaders use this for ``valid_from``.
    started_at: datetime


class ExpectationSet(BaseModel):
    """Base class for a loader's Standardized-to-Curated validation
    suite.

    Per ``05_DATA_PIPELINE.md`` "Validation gate": each loader
    declares a Pydantic-modelled ``ExpectationSet`` evaluated before
    any Curated row is written. Records that fail route to
    ``catalog.ingestion_quarantine``; suite-level failures fail the
    run with ``ExpectationSuiteFailed``.

    Concrete loaders subclass this and add domain-specific fields
    (row_count_min, not_null_columns, etc.). Slice 1 ships only the
    base type — the validation evaluator lands with the loader DAG
    runner in slice 2.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    suite_failure_threshold: float = 0.2
    """Fraction of records (0-1) that may fail before the run aborts.

    The default 0.2 (20%) follows the architecture's "suite-level
    failure" example. Per-loader policy may tighten or loosen this.
    """


__all__ = [
    "CuratedWriteBatch",
    "ExpectationSet",
    "LoaderContext",
    "RawAsset",
    "StandardizedAsset",
]
