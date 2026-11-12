"""``curated.feature`` writes + scenario-aware reads.

Per ``docs/architecture/06_CANONICAL_DATA_MODEL.md`` ``curated.feature``.
This is per-project canonical state — the backend handle is itself
project-scoped (see ``StorageManager.open_project_backend``), so no
``project_id`` parameter appears on individual methods.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, NamedTuple, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import (
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IndicatorResultSetId,
    IngestionRunId,
    ScenarioId,
)


class FeatureRow(BaseModel):
    """One row from ``curated.feature``.

    ``geometry`` is carried as a WKB hex string in the row model so the
    repository surface stays Pydantic-friendly across backends. The
    DuckDB adapter (M4) handles encode/decode.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: FeatureId
    feature_type_id: FeatureTypeId
    type_slug: str
    source_id: DataSourceId
    ingestion_run_id: IngestionRunId
    geometry_wkb_hex: str
    name: str | None = None
    source_record_ref: str
    attributes_json: dict[str, Any] = {}
    valid_from: datetime
    valid_to: datetime | None = None
    is_current: bool
    created_at: datetime


class SpatialFeature(NamedTuple):
    """Compact spatial projection plus the lineage needed for cache identity."""

    id: FeatureId
    ingestion_run_id: IngestionRunId
    type_slug: str
    geometry_wkb_hex: str
    attributes_json: dict[str, Any]


class GridBlock(NamedTuple):
    """One stored overview block of the grid block pyramid: its zoom and
    Web-Mercator block key, its first member's real id and name, and the mean
    population of its members."""

    z: int
    kx: int
    ky: int
    id: str
    name: str | None
    population_total: float | None


BlockRule = Literal["mean", "weighted", "peak"]


def block_rule(unit: str | None, aggregation_method: str | None) -> BlockRule:
    """How an overview block shows its members' values: the one rule of the bake
    and of dynamic tiles. It stays on the per-cell scale the map's classes are cut
    on. A count takes its busiest cell: the mean of a sparse count is a fraction
    under every class, so a block holding restaurants would read as empty, and a
    sum would leave the scale as the blocks grow. A slug declaring
    ``weighted_mean`` is averaged over residents; the rest over cells."""
    if unit == "count":
        return "peak"
    return "weighted" if aggregation_method == "weighted_mean" else "mean"


class TileIndicator(NamedTuple):
    """One indicator result set a dynamic grid tile carries, as an attribute
    named by its slug — the same name the baked archive gives it, so one paint
    expression reads either. ``block`` is the slug's :func:`block_rule`."""

    result_set_id: IndicatorResultSetId
    slug: str
    block: BlockRule


class GridPyramidBuild(NamedTuple):
    """What one grid pyramid build stored: grid cells keyed, and blocks."""

    cells: int
    blocks: int


@dataclass(frozen=True)
class PointFeatures:
    """Current point features of one type as columns, in ``created_at, id``
    order: coordinates, and each requested attribute as the text of its JSON
    value (``->>``; ``"null"`` for a JSON null, ``None`` where the key is
    absent)."""

    ids: Sequence[FeatureId]
    ingestion_run_ids: Sequence[IngestionRunId]
    x: Any
    y: Any
    attributes: Mapping[str, Sequence[str | None]]

    def __len__(self) -> int:
        return len(self.ids)


class FeatureWrite(BaseModel):
    """Input shape for ``bulk_insert_features``.

    ``id`` is optional and acts as a provisional same-batch handle.
    On first insert the repository may use it verbatim; when an
    existing logical feature is replaced, the repository may allocate
    a fresh persisted row id. Pre-allocating ids client-side remains
    the supported pattern when a loader needs to reference its own
    features inside one ``CuratedWriteBatch`` (e.g.
    ``RasterGridLoader`` emitting cells + observations + containment
    relationships in one atomic apply), but ``apply_curated_write_batch``
    resolves those provisional ids to the actual current row ids before
    dependent rows are written.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: FeatureId | None = None
    feature_type_id: FeatureTypeId
    type_slug: str
    source_id: DataSourceId
    ingestion_run_id: IngestionRunId
    geometry_wkb_hex: str
    name: str | None = None
    source_record_ref: str
    attributes_json: dict[str, Any] = {}
    valid_from: datetime


class FeatureCountRow(BaseModel):
    """One ``(type_slug, count)`` pair — current features grouped by type.

    Powers the Explore manifest + data-readiness signal. The ``network``
    sentinel counts as 1 (its on-disk edges are not feature rows).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    type_slug: str
    count: int


class FeatureGeoJSONRow(BaseModel):
    """Minimal projection of one current feature for map rendering:
    geometry as a parsed GeoJSON geometry dict + a small property subset.

    Kept separate from ``FeatureRow`` (WKB-hex) so the existing write/read
    path is untouched and the DuckDB adapter can push ``ST_AsGeoJSON``
    into SQL.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: FeatureId
    type_slug: str
    geometry: dict[str, Any]
    name: str | None = None
    properties: dict[str, Any] = {}


class FeatureRepository(Protocol):
    """Atomic write + scenario-aware read surface for ``curated.feature``."""

    def bulk_insert_features(
        self,
        features: Iterable[FeatureWrite],
    ) -> list[FeatureRow]:
        """Insert + retire-current in one transaction.

        Enforces the partial-unique invariant on
        ``(feature_type_id, source_id, source_record_ref)`` where
        ``is_current = true``. Direct UPDATEs to ``is_current`` are
        forbidden — this method is the only legal write path.
        """

    def apply_features(
        self, features: Iterable[FeatureWrite]
    ) -> tuple[list[FeatureRow], list[str]]:
        """``bulk_insert_features``, also returning the ids of the features it
        retired (a changed feature's previous row, and the orphans of a re-apply),
        so the caller can retire what depends on exactly those."""

    def retire_dependents_of(self, feature_ids: Sequence[str]) -> None:
        """Retire the current observations and relationships whose feature, or
        either endpoint, is one of ``feature_ids`` (features just retired), and
        move the generations those retirements touch. Scoped to the ids, so its
        cost follows the batch rather than the project's history."""

    def retire_current_features_of_type(self, feature_type_slug: str) -> int:
        """Retire every current feature of one type, with the current
        observations and relationships that depend on them, and move the
        generations those retirements touch. Returns the number of features
        retired; 0 (and no generation change) when none was current.

        For a type whose producing loader is no longer in the plan (all GTFS
        feeds removed): no write batch will ever name it again, so the
        per-batch orphan retirement of ``bulk_insert_features`` cannot reach it.
        """

    def get(
        self,
        feature_id: FeatureId,
        *,
        scenario_id: ScenarioId | None = None,
    ) -> FeatureRow:
        """Single-row scenario-aware fetch. Raises ``NotFoundError``."""

    def exists_current_feature_type(self, feature_type_slug: str) -> bool:
        """Whether at least one current feature of ``feature_type_slug`` exists.

        This is a scalar planning/readiness probe. Implementations must not
        materialize ``FeatureRow`` objects or geometry to answer it.
        """

    def list_current_feature_attribute(
        self,
        *,
        feature_type_slug: str,
        attribute_key: str,
        scenario_id: ScenarioId | None = None,
    ) -> dict[FeatureId, float | None]:
        """One numeric scalar out of ``attributes_json``, per current feature.

        For kernels and aggregations that need a per-feature number the loader already
        derived (``analysis_region_overlap_fraction``, ``area_km2``) and nothing else.
        Reads the id and the scalar only — pulling whole ``FeatureRow``s would drag a
        city's worth of WKB polygons through Pydantic to fetch one float per cell.

        Scenario-resolved: honours ``feature_add`` and ``feature_remove``, so an added
        cell brings its attribute and a removed one takes its attribute away.

        ``None`` means the attribute is **absent** (or not a number), and callers must
        keep that distinct from ``0.0``. A missing coverage fraction is an error — the
        cell's share of the region is unknown — whereas a zero one is a perfectly
        good weight of nothing.
        """
        ...

    def list_current_features(
        self,
        *,
        feature_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[FeatureRow]:
        """Scenario-aware paginated read of current features.

        When ``scenario_id`` is non-null, the repository resolves the
        ancestor chain via ``ScenarioRepository.resolve_ancestor_chain``
        and applies delta operations (adds union with baseline, removes
        filter out, overrides supersede). Application code never
        composes overlays manually.
        """

    def list_current_feature_ids(
        self,
        *,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
    ) -> list[FeatureId]:
        """Current feature identities without geometry or model materialisation."""
        ...

    def list_current_spatial_features(
        self,
        *,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
    ) -> list[SpatialFeature]:
        """Current spatial rows without unused source and SCD state fields."""
        ...

    def list_current_point_features(
        self, *, feature_type_slug: str, attribute_keys: tuple[str, ...] = ()
    ) -> PointFeatures:
        """Current point features of one type as columns (baseline only)."""
        ...

    def count_current_features_by_type(
        self,
        *,
        scenario_id: ScenarioId | None = None,
    ) -> list[FeatureCountRow]:
        """Count current features grouped by ``type_slug``.

        Backend-agnostic (no geometry serialization) — part of the port
        contract every backend implements. Powers the Explore manifest +
        readiness signal.
        """

    def list_current_features_geojson(
        self,
        *,
        feature_type_slug: str,
        scenario_id: ScenarioId | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        limit: int | None = None,
        include_observations: list[str] | None = None,
    ) -> list[FeatureGeoJSONRow]:
        """Current features of one type, geometry as parsed GeoJSON.

        Optional ``bbox`` (minx, miny, maxx, maxy in EPSG:4326) applies an
        intersect filter; ``limit`` is a hard cap (caller surfaces
        truncation). Geometry serialization is DuckDB-native
        (``ST_AsGeoJSON``); a non-spatial backend would implement its own
        serialization — see ``docs/architecture/03_STORAGE_ABSTRACTION.md``.

        ``include_observations`` merges each named ``curated.observation``
        ``attribute_key``'s current numeric value into the feature's
        ``properties`` (keyed by attribute_key). Powers choropleth layers (e.g.
        grid cells coloured by ``population_total``). Features with no current
        observation for a key simply omit it.
        """

    def read_layer_tile(
        self,
        *,
        type_slug: str,
        z: int,
        x: int,
        y: int,
        scenario_id: ScenarioId | None = None,
        extent: int = 4096,
        buffer: int = 64,
        simplify_tolerance_m: float | None = None,
        include_observation: str | None = None,
        pyramid_key: str | None = None,
        indicator: TileIndicator | None = None,
    ) -> bytes | None:
        """One Mapbox Vector Tile (MVT) for a ``(z, x, y)`` slippy tile, or
        ``None`` when the tile contains no features (HTTP 204).

        ``pyramid_key`` names a stored grid block pyramid (see
        ``build_grid_pyramid``): a grid overview tile then reads its blocks
        instead of building them from the cells. Pass only a key
        ``grid_pyramid_exists`` confirms; ignored for any other tile.

        ``indicator`` (grid tiles only, with a ``pyramid_key``) adds that
        result set's values exactly as the bake does: a native cell carries its
        own value, an overview block the sum over count of its members — the
        population-weighted mean for a weighted slug, falling back to the plain
        mean when the block's weight is zero, or the largest member's value for
        a count (:func:`block_rule`). Only ``ok`` values of cells inside
        the reporting scope count; a cell or block with none carries no value.

        ``include_observation`` bakes that ``curated.observation``
        ``attribute_key``'s current numeric value into each tile feature (the
        MVT-transport counterpart of ``list_current_features_geojson``'s
        ``include_observations``) so choropleth layers colour by it at any zoom.

        DuckDB-native (``ST_AsMVT`` / ``ST_AsMVTGeom`` / ``ST_TileEnvelope``);
        a non-spatial backend would implement its own tiling. The MVT
        ``source-layer`` name is ``type_slug``. Tiles are baseline-only —
        ``scenario_id`` is accepted for interface symmetry but not overlaid.
        ``simplify_tolerance_m`` is an optional Web-Mercator tolerance used for
        line generalization before MVT encoding.
        """

    def grid_pyramid_exists(self, *, pyramid_key: str) -> bool:
        """Whether the grid block pyramid ``pyramid_key`` names is stored."""
        ...

    def build_grid_pyramid(
        self, *, pyramid_key: str, scope: Collection[FeatureId] | None
    ) -> GridPyramidBuild | None:
        """Store the current grid's block pyramid under ``pyramid_key`` and
        drop any other this project held, in one transaction.

        Every current grid cell is keyed to its finest overview block (zoom
        ``PYRAMID_NATIVE_Z - 1``) with its population and whether it is in
        ``scope`` (``None``: every cell is); every overview block, zooms 0 to
        ``PYRAMID_NATIVE_Z - 1``, is stored dissolved in EPSG:3857 with its
        first member's real id, exactly the blocks the PMTiles bake builds.
        Idempotent: ``None`` when the key is already stored, which is checked
        again under the build's lock so two concurrent builds store one."""
        ...

    def grid_block_rows(self, *, pyramid_key: str, z: int) -> list[GridBlock]:
        """The stored blocks of one overview zoom, ordered by block key — the
        value-level agreement surface between the pyramid, the bake's overview
        export and the two engines."""
        ...

    def baked_indicator_slugs(self, type_slug: str) -> tuple[str, ...]:
        """Indicator slugs whose current baseline values a layer can bake into
        its tiles as attributes, all of them, by slug. Empty when the layer has
        no numeric results. How many to bake, and which first, is the caller's
        (``ghsci.spatial.pmtiles.bakeable_slugs``)."""
        ...

    def baked_result_set_ids(self, slugs: tuple[str, ...]) -> dict[str, list[str]]:
        """Current succeeded baseline result_set ids per slug (all network
        modes, sorted) — the exact rows ``/values`` serves. The bake-key
        material: any supersession of a baked slug's results changes it, so an
        unchanged key proves an existing baked archive still agrees with
        ``/values``. Empty input → empty dict."""
        ...

    def export_layer_flatgeobuf(
        self,
        *,
        type_slug: str,
        output_path: Path,
        include_observation: str | None = None,
        include_indicators: tuple[str, ...] = (),
        indicator_scope: Collection[FeatureId] | None = None,
    ) -> None:
        """Stream a current baseline layer to EPSG:4326 FlatGeobuf.

        ``include_indicators`` bakes each named indicator's current baseline
        value onto the feature as its own tile attribute, so the choropleth can
        paint from the tile instead of MapLibre feature-state.
        ``indicator_scope`` keeps those values on the listed features only and
        exports NULL elsewhere, so tiles carry exactly what ``/values`` serves
        (the reporting scope); ``None`` keeps every feature's value.

        This is the build-plane handoff to an external tile materializer. It
        must use database-native export rather than materializing domain rows or
        geometry in Python. ``output_path`` must not already exist.
        """

    def export_layer_overviews_flatgeobuf(
        self,
        *,
        type_slug: str,
        finest_block_m: float,
        output_paths: Sequence[Path],
        include_observation: str | None = None,
        include_indicators: tuple[str, ...] = (),
        indicator_scope: Collection[FeatureId] | None = None,
    ) -> None:
        """Stream a layer's overview levels, one EPSG:4326 FlatGeobuf each.

        ``output_paths[i]`` aggregates features into square blocks of side
        ``finest_block_m * 2**i`` (Web-Mercator meters, keyed on feature
        centroids). A block's geometry is the union of its members, its
        ``id``/``name`` come from one member (``min``), the observation is
        averaged, and each indicator is averaged. Slugs whose definition
        declares ``aggregation_method = 'weighted_mean'`` are weighted by the
        members' ``population_total`` instead, falling back to the plain mean
        where a block has no population, and a count takes its largest member
        (:func:`block_rule`). These levels feed the pyramid
        archive's overview zooms, whose per-tile cost is then bounded however
        large the region is.

        Each block is exactly four blocks of the level below, so an engine may
        build a level from the one below it (from sums and counts, not from
        means). Averages may then differ from a direct aggregation in the last
        bits. The same database-native contract as ``export_layer_flatgeobuf``
        applies, no path may already exist, and ``network`` is not supported.
        """

    def digest_current_features(self, *, feature_type_slug: str) -> str:
        """Order-independent identity of one layer's current rows.

        Both adapters compute ``count | md5(sorted (id, ingestion_run_id))``
        inside their own engine, which is what makes agreement across backends
        a value-level claim — the cross-backend parity checks and the
        migration tool's verification both rest on exactly this method.
        """
        ...

    def digest_current_feature_attribute(
        self, *, feature_type_slug: str, attribute_key: str
    ) -> str:
        """Identity of one feature attribute's current VALUES (not lineage)."""
        ...

    def export_layer_geoparquet(
        self,
        *,
        type_slug: str,
        output_path: Path,
        include_observation: str | None = None,
        include_indicators: tuple[str, ...] = (),
        indicator_scope: Collection[FeatureId] | None = None,
        file_metadata: Mapping[str, str] | None = None,
        include_attributes: tuple[str, ...] = (),
    ) -> None:
        """Write a current baseline layer as EPSG:4326 GeoParquet.

        The analytics-lane counterpart to ``export_layer_flatgeobuf``: same
        database-native contract (no domain rows, no Python geometry), same
        "``output_path`` must not already exist", different destination
        format and a different consumer. FlatGeobuf feeds tippecanoe and is
        read once; this feeds DuckDB and is read repeatedly, so both editions
        write it through the one GeoParquet writer
        (``ghsci.storage.duckdb.geoparquet``): rows ordered by Hilbert index,
        then id, which keeps a re-export of unchanged data byte-identical and
        gives each row group a compact extent.

        No overview blocks: they are a tiling concern, and an analytical
        reader wants native resolution. ``network`` raises
        ``ValueError`` — its geometry already lives in an immutable
        GeoParquet artifact, which a snapshot references rather than copies.

        ``geometry`` carries Parquet's native GEOMETRY type in OGC:CRS84 and
        the file one ``geo`` key (format 1.0.0) naming it as the primary WKB
        column, so DuckDB, GDAL and GeoPandas all read it as geometry without
        help. An empty layer has no ``geo`` key, only the native type.
        ``file_metadata`` adds key-value pairs beside it (the snapshot's
        ``attribution``); a key is a lowercase name, and ``geo`` is the
        writer's own. Each of ``include_attributes`` (a lowercase name) is a
        string column of that ``attributes_json`` key's value as JSON text
        (``true``), null where a feature has no such key.
        """


__all__ = [
    "BlockRule",
    "FeatureCountRow",
    "FeatureGeoJSONRow",
    "FeatureRepository",
    "FeatureRow",
    "FeatureWrite",
    "GridBlock",
    "GridPyramidBuild",
    "PointFeatures",
    "SpatialFeature",
    "TileIndicator",
    "block_rule",
]
