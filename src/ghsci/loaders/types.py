"""Loader IDL types.

Per ``docs/architecture/05_DATA_PIPELINE.md`` "Loader contract" + the
zone definitions in the same doc. Every loader step returns one of
these typed values; the loader DAG runner consumes them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, InstanceOf

from ghsci.domain import SourceUpdateMode
from ghsci.spatial.lattice import Lattice
from ghsci.storage.grid_layers import GridLayerWrite
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureId,
    IngestionRunId,
    ProjectId,
    ScenarioId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.loader_manifest import RequiredArtifact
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


class ResolvedSource(BaseModel):
    """Immutable upstream identity selected once for one loader attempt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_key: str
    provider: str
    source_uri: str
    identity_sha256: str
    validator_kind: str | None = None
    validator_value: str | None = None
    content_sha256: str | None = None
    expected_size: int | None = None
    selector_fingerprint: str | None = None
    resolved_at: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)


class ExternalFileReport(BaseModel):
    """One external file a loader reads, reported for the raw-zone inventory.

    Derived loaders that read external files (``RasterGridLoader``,
    ``GtfsLoader``, ``RegionLoader`` ``kind="file"``) have no ``RawAsset`` —
    their inputs arrive via validated params. The optional classmethod
    ``external_file_reports(params) -> list[ExternalFileReport]`` (same
    optional-hook pattern as ``resolve_runtime_params`` /
    ``source_fingerprint``) lets them declare those files; the runner hashes
    + stats each one and registers a raw-zone ``catalog.file_asset`` row so
    the Data page can show what the project was built from.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: Path
    format: str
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

    Carries features, observations, relationships and grid layers that
    must be written **atomically** to ``curated.*``. Per
    ``05_DATA_PIPELINE.md`` "CuratedWriteBatch with relationships":
    grid_cell features and their containment relationships to the
    parent region land in one batch so the closure table stays
    consistent with the base rows.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    features: list[FeatureWrite] = []
    observations: list[ObservationWrite] = []
    relationships: list[RelationshipWrite] = []
    lattice: InstanceOf[Lattice] | None = None
    """What the ``row`` and ``col`` of the squares count in, with a batch of them."""
    grid_layers: list[InstanceOf[GridLayerWrite]] = []
    """The values on the grid, one write per key (ADR 0028)."""
    retired_grid_layers: list[str] = []
    """The keys this run leaves with no layer, as ``retired_observation_scopes`` does
    for observations."""
    retired_observation_scopes: list[tuple[str, str]] = []
    """``(feature type, attribute key)`` this run leaves with no current value. An
    empty batch replaces nothing, so a loader whose values sit on features other loaders
    keep must say so when a run finds nothing. It retires the key's observations on every
    kind of place, and leaves its layer. The output manifest digests these scopes, which
    is what proves the emptiness to a later reuse."""
    # Run-level diagnostics/provenance. Persisted on ingestion_run, never copied
    # into every feature or observation.
    details_json: dict[str, Any] = Field(default_factory=dict)
    required_artifacts: list[RequiredArtifact] = Field(default_factory=list)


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

    # Filesystem scratch paths — these live under the
    # orchestrator-supplied ``scratch_dir`` and are NOT durable.
    # Operators or TTL/cleanup may reclaim them between runs.
    # ``raw_dir`` is content-addressed (sha256-prefixed);
    # ``standardized_dir`` holds the Standardized-zone artifacts;
    # ``work_dir`` is per-run scratch for temp files.
    raw_dir: Path
    standardized_dir: Path
    work_dir: Path

    # Durable per-project artifact root. Survives scratch cleanup;
    # used by loaders that emit files referenced from canonical
    # ``curated.feature`` rows (e.g. ``NetworkLoader``'s pickled
    # graph). Loaders that don't emit such artifacts ignore this.
    # Populated by the runner from a deployment-level durable root
    # parallel to ``scratch_dir``. ``None`` is supported for
    # legacy callers that don't yet plumb a durable root —
    # consumers of the artifact must raise loud if they need it
    # but it isn't set, never silently fall back to scratch.
    # Tier-2 (per-project, input-addressed) artifact cache root —
    # see ``_artifact_cache.durable_base``.
    artifact_dir: Path | None = None

    # Durable CROSS-PROJECT cache root (``DeploymentConfig.cache.dir``).
    # Tier-1 source downloads (OSM region extract, population country
    # raster) land here keyed by source identity, so the same bytes
    # serve every project in that region — see
    # ``_artifact_cache.durable_base(..., tier=1)``. ``None`` (legacy
    # callers / tests) degrades to per-run scratch (re-download each run).
    cache_dir: Path | None = None

    # SQLite control-plane path used only for cache metadata and cross-process
    # leases. Large payloads remain under ``cache_dir``/``artifact_dir``.
    # ``None`` keeps isolated tests and unbound legacy callers on the local
    # staging implementation.
    cache_catalog_path: Path | None = None

    # ``DeploymentConfig.cache.enabled`` — the global caching kill switch. Threaded
    # here so a loader that manages a process-global cache (the NetworkLoader's osmnx
    # HTTP cache) can honour it independently of ``cache_dir`` being set (production
    # passes a cache root regardless). All shared file-cache primitives and the
    # runner's output-manifest reuse honor this switch.
    cache_enabled: bool = True

    # SHA-256 of the external source bytes when the loader declares a source
    # fingerprint. Threaded from the runner so provenance does not re-read the file.
    source_content_sha256: str | None = None

    # Fetch consumes this exact selection, per source part, and never resolves
    # mutable source metadata a second time during the same attempt.
    resolved_sources: dict[str, ResolvedSource] = {}

    # Per-loader input fingerprint = the runner's idempotency material
    # (params + upstream ingestion ids + source content). The default
    # Tier-2 cache key for whole-output derivations (network graph,
    # GTFS stats): any input change → a different fingerprint → a cache
    # miss → a rebuild. ``None`` only for callers that build a context
    # without the runner (rare; such loaders supply their own key).
    input_fingerprint: str | None = None

    # Operational rebuild intent, also used to repair failed output proof.
    # Bypasses artifact hits without changing an already resolved source.
    # Source freshness is separately governed by source_update_mode.
    force_refresh: bool = False
    source_update_mode: SourceUpdateMode = "use_available"

    # Resolved loader parameters (Pydantic model dump from the
    # ``ProjectConfig.sources.<slot>.params`` after preset merging).
    params: dict[str, Any] = {}

    # Wall-clock at run start; loaders use this for ``valid_from``.
    started_at: datetime


def grid_layer(
    ctx: LoaderContext,
    attribute_key: str,
    *,
    unit: str | None,
    lineage: dict[str, Any],
    feature_ids: Sequence[FeatureId],
    values: Sequence[float | None] | np.ndarray,
) -> GridLayerWrite:
    """The layer a loader writes for ``attribute_key``: one value per square of
    ``feature_ids``, a null where it is ``None`` or not finite."""
    numbers = np.asarray(values, dtype=np.float64)
    return GridLayerWrite(
        attribute_key=attribute_key,
        unit=unit,
        lineage_json=lineage,
        source_id=ctx.source_id,
        ingestion_run_id=ctx.ingestion_run_id,
        feature_ids=feature_ids,
        values=np.where(np.isfinite(numbers), numbers, np.nan),
    )


class ExpectationSet(BaseModel):
    """Base class for a loader's Standardized-to-Curated validation
    suite.

    Per ``05_DATA_PIPELINE.md`` "Validation gate": each loader
    declares a Pydantic-modelled ``ExpectationSet`` evaluated against
    the loader's ``CuratedWriteBatch`` before any Curated row is
    written. The runner's evaluator (slice 7) checks the suite-level
    expectations declared here; loaders themselves may also raise
    ``ExpectationSuiteFailed`` from inside ``derive`` / ``to_curated``
    when a constraint they alone can verify trips.

    Concrete loaders subclass this and add domain-specific fields:
    ``expected_min_features``, ``expected_min_observations``, etc.
    The base fields below are common across all loaders.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    expected_min_features: int = 0
    """Reject the run if the batch produced fewer than this many
    feature rows. ``0`` (default) skips the check — appropriate for
    loaders whose primary output is observations or relationships."""

    expected_min_observations: int = 0
    """Reject the run if the batch produced fewer than this many
    observation rows. ``0`` (default) skips the check."""

    expected_min_relationships: int = 0
    """Reject the run if the batch produced fewer than this many
    relationship rows. ``0`` (default) skips the check."""


# ---------------------------------------------------------------------------
# Optional loader hooks (the loader-author contract, in one declarative place).
#
# The runner probes each via ``getattr(cls, "<name>", None)`` — every hook is
# INDIVIDUALLY OPTIONAL — and these Protocols type the probe results at the call
# site (``runner.py``) so a signature drift is a type error, and give loader
# authors one place to read the contract instead of the runner internals.
# ---------------------------------------------------------------------------


class ResolveRuntimeParamsHook(Protocol):
    """Optional loader classmethod: inject runtime-derived params (e.g. an AOI
    bbox or a fetched ``source_path``) once upstreams resolve, BEFORE the source
    fingerprint + idempotency key. Must return params that still satisfy the
    spec's ``parameters_model`` — the runner re-validates the return immediately,
    so an injected-key typo fails loud there."""

    def __call__(
        self,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]: ...


class SourceFingerprintHook(Protocol):
    """Optional loader classmethod: a content hash of any external input the
    loader reads. MUST return a non-empty hash or raise — NEVER ``None`` for
    "missing/unreadable", which would collapse the idempotency key to params-only
    and silently reuse a stale succeeded ingestion_run. Derived loaders with no
    external content omit it."""

    def __call__(self, params: dict[str, Any]) -> str: ...


class KeyParamsHook(Protocol):
    """Optional loader staticmethod: the part of its (already de-plumbed) params
    that says what its output is, for what only the loader knows. A GTFS upload is
    staged under a new name on every apply and is identified by its position; a
    feed's fetch spec carries settings that name no other file. Must keep every
    param that can change a stored row: a dropped one lets a changed setting
    reuse the old output."""

    def __call__(self, params: dict[str, Any]) -> dict[str, Any]: ...


class SourceSelectorHook(Protocol):
    """Name the source parts a step reads: ``{part: source_key}``. A step with one
    source uses the single part ``""``."""

    def __call__(self, params: dict[str, Any]) -> dict[str, str]: ...


class ResolveSourceHook(Protocol):
    """Select an immutable upstream identity per part before opening the ingestion
    run. ``pinned`` holds the parts to reuse as they are; resolve the rest."""

    def __call__(
        self,
        params: dict[str, Any],
        *,
        cache_catalog_path: Path | None,
        cache_enabled: bool,
        source_update_mode: SourceUpdateMode,
        pinned: Mapping[str, ResolvedSource],
    ) -> dict[str, ResolvedSource]: ...


class ExternalFileReportsHook(Protocol):
    """Optional loader classmethod: declare external files the loader reads (which
    have no ``RawAsset``) so the runner hashes + registers a raw-zone
    ``catalog.file_asset`` row per file. See :class:`ExternalFileReport`."""

    def __call__(self, params: dict[str, Any]) -> list[ExternalFileReport]: ...


class DeriveHook(Protocol):
    """The derived-loader entry point (instance method): turn the resolved
    :class:`LoaderContext` + upstream results into a :class:`CuratedWriteBatch`.
    Loaders with ``provider="derived"`` implement this; external-fetch loaders use
    the ``raw_fetch`` → ``standardize`` → ``to_curated`` chain instead."""

    def __call__(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch: ...


class BuildFiltersHook(Protocol):
    """Optional loader classmethod: declare the Filter-phase filters for this layer,
    built from its validated params. Runs AFTER Build, BEFORE Validate/Persist — the
    runner applies the returned filters to the ``CuratedWriteBatch`` via
    ``loaders.filters.apply_filters``. Loaders with nothing to filter omit it (the
    Filter phase is then a no-op). Return type is ``list[FeatureFilter]``."""

    def __call__(self, params: dict[str, Any]) -> list[Any]: ...


__all__ = [
    "BuildFiltersHook",
    "CuratedWriteBatch",
    "DeriveHook",
    "ExpectationSet",
    "ExternalFileReport",
    "ExternalFileReportsHook",
    "KeyParamsHook",
    "LoaderContext",
    "RawAsset",
    "ResolvedSource",
    "ResolveRuntimeParamsHook",
    "ResolveSourceHook",
    "SourceFingerprintHook",
    "SourceSelectorHook",
    "StandardizedAsset",
]
