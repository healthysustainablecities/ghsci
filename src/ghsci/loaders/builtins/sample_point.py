"""``SamplePointLoader`` — generates accessibility origin points and
writes spatial_containment relationships from grid cells to those
points (M10 slice 10.1; origin-model selector slice 2b).

Per ``docs/architecture/M10_PLAN.md`` slice 10.1: the foundation
loader for the indicator subsystem. Every sample-point indicator
(Family 1-3) reads observations attached to features this loader
emits; every grid-cell + city-grain indicator (Family 4-5) walks
the closure ``region → grid_cell → sample_point`` written here.

**Two origin models** (``origin_model`` param), both producing
``sample_point`` features that feed the *same* indicator graph —
the choice only changes how origin points are placed, never an
indicator's definition:

- ``street_sample_points`` (default; the GHSCI method, Liu et al.
  2022): walk each network edge, emit a point every ``interval_m``
  (default 30 m — legacy GHSCI v0 + Higgs et al. 2019), then
  point-in-polygon each against the grid cells for containment.
- ``grid`` (the industry-standard method — r5py / Conveyal / IPEA):
  emit exactly one origin at each grid cell's centroid, with a 1:1
  containment edge to that cell. Per-cell aggregation (Family 4)
  becomes an identity rather than a mean over many points.

Workflow (linear; no cascade — single loader, single derivation):
1. Read the upstream ``network`` sentinel. The ``street_sample_points``
   model rebuilds the OSMnx graph from its GeoArrow GeoParquet
   ``nodes_path``/``edges_path`` to walk edges; the ``grid`` model
   needs only the sentinel's ``target_crs`` (no graph rebuild).
2. Load upstream grid_cell features (RasterGridLoader output).
3. Generate ``sample_point`` features per the selected
   ``origin_model`` (edge-walk or cell-centroid).
4. Emit a ``RelationshipWrite(parent=grid_cell,
   child=sample_point, kind="spatial_containment")`` per point.
5. Atomic CuratedWriteBatch — features + relationships land
   together. The closure-table maintenance handles the
   ``region → grid_cell → sample_point`` ancestor chain that
   indicator Family 5's ``grouped_by="region"`` walks at compute
   time.

**Sample-point density**: 30 m default matches the legacy GHSCI v0
+ the Higgs et al. *Urban Liveability Index* paper (Cities, 2019).
Operators with a research design wanting denser sampling (e.g.,
campus-scale or kerb-level analysis) lower it; <10 m starts hitting
OSMnx's edge-resolution noise floor where coincident interpolated
points within a single edge stop adding information.

**Coordinate reference system**: the upstream network graph is
already in the project's metric CRS (M8 NetworkLoader's
``target_crs`` parameter, default EPSG:3857). Sample points
inherit that CRS — the ``interval_m`` parameter is honest metres
because the projection is metric. Containment polygon-in-polygon
test against the grid_cell features (which live in EPSG:4326 per
RasterGridLoader) reprojects on the fly via shapely + pyproj.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator
from shapely.geometry.base import BaseGeometry

from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.builtins._upstreams import decode_wkb_hex
from ghsci.loaders.columnar import ColumnarCuratedBatch
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.filters import (
    FeatureFilter,
    ThresholdFilter,
    preapplied_filter_identities,
)
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
)
from ghsci.settings.threshold import Threshold
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite

_LOG = logging.getLogger("ghsci.loaders.sample_point")


def _endpoint_coordinate_arrays(nodes_xy: Any, u: Any, v: Any) -> tuple[Any, Any, Any]:
    """Return aligned endpoint coordinates and a positional validity mask.

    Endpoint labels repeat across ordinary street edges. Convert each pandas
    validity Series to an array before combining so label alignment cannot
    expand the result through a duplicate-index join.
    """
    u_xy = nodes_xy.reindex(u)
    v_xy = nodes_xy.reindex(v)
    return (
        u_xy.to_numpy(),
        v_xy.to_numpy(),
        u_xy.notna().all(axis=1).to_numpy() & v_xy.notna().all(axis=1).to_numpy(),
    )


class _SamplePointAttributes(Sequence[dict[str, Any]]):
    """Typed sample columns with on-demand compatibility dictionaries.

    Storage consumes each mapping once while encoding a bounded Arrow batch.
    NumPy-backed values avoid retaining one Python dict with duplicated keys
    for every metro-scale origin.
    """

    __slots__ = (
        "_cell_ids",
        "_cell_pop",
        "_container",
        "_edge_of_point",
        "_kept",
        "_n1_dist",
        "_n2_dist",
        "_point_index",
        "_u",
        "_v",
    )

    def __init__(
        self,
        *,
        kept: Any,
        edge_of_point: Any,
        u: Any,
        v: Any,
        point_index: Any,
        n1_dist: Any,
        n2_dist: Any,
        container: Any,
        cell_ids: list[Any],
        cell_pop: dict[Any, float],
    ) -> None:
        self._kept = kept
        self._edge_of_point = edge_of_point
        self._u = u
        self._v = v
        self._point_index = point_index
        self._n1_dist = n1_dist
        self._n2_dist = n2_dist
        self._container = container
        self._cell_ids = cell_ids
        self._cell_pop = cell_pop

    def __len__(self) -> int:
        return len(self._kept)

    def __getitem__(self, index: int | slice) -> Any:
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        point = int(self._kept[index])
        edge = int(self._edge_of_point[point])
        attrs: dict[str, Any] = {
            "edge_u": str(self._u[edge]),
            "edge_v": str(self._v[edge]),
            "point_index": int(self._point_index[point]),
            "n1": str(self._u[edge]),
            "n2": str(self._v[edge]),
            "n1_distance": float(self._n1_dist[point]),
            "n2_distance": float(self._n2_dist[point]),
        }
        cell_index = int(self._container[point])
        if cell_index >= 0 and self._cell_ids[cell_index] in self._cell_pop:
            attrs["cell_population"] = self._cell_pop[self._cell_ids[cell_index]]
        return attrs


# ---------------------------------------------------------------------
# Loader params + expectations.
# ---------------------------------------------------------------------


class SamplePointLoaderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_type_id: str
    """Pre-registered ``feature_type.id`` for ``sample_point``
    (``geometry_family="point"``)."""

    region_record_ref: str = "project_region"

    analysis_region_record_ref: str | None = None
    """``source_record_ref`` of the **unbuffered analysis region** to clip origins
    to (the resolver sets it to ``project_region``). When set, only sample points
    whose geometry falls inside this polygon are emitted — legacy v0
    ``urban_sample_points`` (``ST_Intersects(point, urban_study_region)``).

    This is the correct edge-effect clip: the network / destinations / density
    cells span the buffered acquisition region (so a border origin routes fairly
    into the buffer), but the *origins* must lie in the analysis region or buffer
    points pollute the reported grid/city indicators. Do NOT confuse with
    ``clip_to_grid_cells`` — grid cells span the buffered region, so that knob does
    NOT restrict origins to the analysis region. ``None`` = no analysis-region clip
    (test/no-buffer paths)."""

    origin_model: Literal["street_sample_points", "grid"] = "street_sample_points"
    """Where origin points come from (set by the resolver from
    ``street_network.pedestrian_sample_model``). ``street_sample_points`` (default)
    interpolates points every ``interval_m`` along the network;
    ``grid`` emits one origin at each grid-cell centroid (1:1 containment).
    Under ``grid`` the per-edge knobs (``interval_m``, ``clip_to_grid_cells``,
    ``exclude_open_space``, ``source_record_ref_prefix``) do not apply."""

    interval_m: float = 30.0
    """Spacing between consecutive sample points along each network
    edge, in metres. Default 30 m matches GHSCI v0 + Higgs et al.
    2019 *Urban Liveability Index*. Lower for higher-resolution
    research designs (campus / kerb-level), but values <10 m start
    producing coincident interpolated points within OSMnx's edge-
    resolution noise floor."""

    grid_crs: str
    """Coordinate reference system the upstream RasterGridLoader writes
    its grid_cell polygons in. **REQUIRED** — no default.

    Codex slice-10.1 round-3 review #1: a default is a silent
    assumption that can drift if a future RasterGridLoader variant (or
    an operator's custom loader) ships polygons in a different
    CRS. Even if that default is correct for v1 RasterGridLoader today,
    making it implicit hides the contract from the operator and
    makes drift undetectable.

    For v1 ``RasterGridLoader`` (per ``loaders/builtins/raster_grid.py``):
    grid_cell polygons are canonical EPSG:4326 → set ``grid_crs="EPSG:4326"``.

    Containment runs in metric space: the loader reprojects each
    grid cell from ``grid_crs`` into the network's CRS (read from
    ``graph.graph['crs']``) before the ``covers()`` test. When
    the two CRSes match, reprojection is a no-op."""

    source_record_ref_prefix: str = "sp"

    clip_to_grid_cells: bool = False
    """When ``True``, only emit sample points that fall inside at
    least one upstream grid_cell. When ``False`` (default), emit
    every sample point along every network edge regardless of
    grid_cell coverage.

    Legacy GHSCI v0 parity: when ``ProjectConfig.region.buffer_m``
    is set (the legacy ``study_buffer`` step), the network is built
    from the buffered region (``project_region_buffered``) and so
    extends outside the urban polygon to capture peripheral edges
    that pedestrians might walk through. Sample points along those
    buffer edges fall OUTSIDE the urban polygon — and outside the
    grid_cell set, which is clipped to the urban polygon by
    RasterGridLoader.

    Without this clip, suburban sample points get density
    observations alongside urban ones. The within-city z-score
    standardisation in ``sp_walkability_index`` (default
    ``reference="within_city"``) then mixes urban and suburban
    distributions, dragging the urban-area z-scores up by 100+ %.

    Set ``True`` to drop sample points without grid_cell coverage —
    matches legacy v0 behaviour where sample points stayed inside
    the urban polygon while the network extended into the buffer."""

    dedup_coincident: bool = False
    """When ``True``, drop geometrically-coincident sample points (e.g. the
    duplicate points emitted at a junction where several edges share a start
    node), as legacy GHSCI's ``_07_locate_origins_destinations`` does
    (``DELETE … st_equals``). Resolver-owned from the methodology
    (``dedup_junctions``); the project setting ``sample_points.dedup_coincident`` is
    not read."""

    exclude_highways: tuple[str, ...] = Field(
        default=(),
        # Left out of every dump while empty, so the stored parameters and the
        # fingerprint (both inputs of the ingestion key) of every project that does
        # not set it stay byte-identical.
        exclude_if=lambda value: not value,
    )
    """OSM ``highway`` values on which no sample point is placed: the point is
    dropped, as a point in a junction is, before the walk is thinned. Matched on
    the edge's whole ``highway`` text, so an edge OSMnx tagged with several kinds
    (``"residential|trunk"``) is kept. Legacy GHSCI parity
    (``_07_locate_origins_destinations`` ``WHERE highway NOT IN ('trunk',
    'trunk_link')``); ``()`` places points on every street. Needs the network's
    ``highway`` column (the legacy fold artifact); the loader refuses to run
    without it. The resolver sets it from ``origin_excluded_highways`` of the
    methodology."""

    integer_offsets: bool = Field(
        default=False,
        exclude_if=lambda value: not value,
    )
    """When ``True``, round ``n1_distance`` and ``n2_distance`` (a point's distance
    along its street to the two end nodes) to whole metres, half to even, as legacy
    GHSCI stores them (``_07``: ``ST_Length(...)::int``). The resolver sets it from
    ``origin_integer_offsets`` of the methodology."""

    open_space_surface: Literal["public", "all_areas"] = Field(
        default="public",
        exclude_if=lambda value: value == "public",
    )
    """Which open space ``exclude_open_space`` keeps points out of. ``"public"``: the
    upstream ``open_space`` features (public Areas of Open Space only). ``"all_areas"``:
    every Area of Open Space, public or not, as legacy GHSCI (``_06``
    ``open_space_areas``), built here from the OSM data in the network's CRS (the
    upstream features are stored in EPSG:4326, and the round trip moves a polygon
    corner by about a millimetre, which decides a point sitting on it). The resolver
    sets it from ``origin_open_space_surface`` of the methodology."""

    exclude_open_space: bool = False
    """When ``True``, drop sample points whose geometry intersects an upstream
    ``open_space`` feature (points along paths *through* parks are not
    residential origins). Legacy GHSCI v0 parity
    (``_07_locate_origins_destinations`` ``DELETE … USING open_space_areas …
    ST_Intersects``); opt-in like the other legacy filters.

    Which open space this is depends on ``open_space_surface``: by default the
    **public** areas ``OpenSpaceLoader`` emits, which is what ghsci's access
    indicators use; legacy's ``open_space_areas`` table also holds the not-public
    areas (private gardens, sports grounds), 160 of Las Palmas's origins lie in
    them, and ``open_space_surface="all_areas"`` excludes those too."""

    origin_pop_threshold: Threshold = Threshold()
    """Minimum population of a pedestrian sample's containing grid cell.
    Applied in the ingestion Filter phase: samples whose cell holds fewer than
    ``value`` people are dropped, so walkability is not sampled where it is
    uncertain anyone lives. Compared against ``round(cell_population)``.
    Disabled by default, in the loader and in ``SamplePointsConfig.origin_pop_threshold``
    (the project-config default): a project opts in, e.g. at 1.0."""

    @field_validator("interval_m")
    @classmethod
    def _positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError(f"interval_m must be > 0; got {value!r}")
        return value


class SamplePointExpectations(ExpectationSet):
    expected_min_features: int = 1
    expected_min_relationships: int = 1
    """At least one sample point and at least one containment edge.
    A real-city apply produces tens of thousands; tests with synthetic
    micro-graphs may produce 1-2."""


# ---------------------------------------------------------------------
# Loader.
# ---------------------------------------------------------------------


@source_loader(
    provider="derived",
    integration_role="sample_points",
    upstream_loaders=["region", "network", "raster_grid", "open_space", "osm"],
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
    produces_feature_types=["sample_point"],
    produces_relationship_kinds=["spatial_containment"],
    parameters=SamplePointLoaderParams,
    expectation_set=SamplePointExpectations,
    impl_version="2",
)
class SamplePointLoader:
    """Generates evenly-spaced sample points along the pedestrian
    network; writes containment relationships into grid_cells."""

    #: The attribute the origin filter reads — the containing grid cell's
    #: population, stamped onto each sample point during Build (the cell owns the
    #: value; the attribute-only Filter predicate needs it on the point). Single
    #: source for the stamp sites + the filter so the stamp/consume contract can't
    #: silently drift into a no-op.
    _CELL_POPULATION_ATTR = "cell_population"

    @classmethod
    def build_filters(cls, params: dict[str, Any]) -> list[FeatureFilter]:
        """Filter phase: drop origins whose containing cell's population
        (stamped as ``cell_population``) is below the configured threshold —
        don't sample accessibility where habitation is uncertain. Origins with no
        ``cell_population`` (outside the grid, or a cell with no population) are
        kept or dropped per ``origin_pop_threshold.on_missing`` (defaults to
        ``"keep"``; the legacy-parity example sets ``"drop"``, since no known
        population cannot meet a minimum-population gate)."""
        p = SamplePointLoaderParams.model_validate(params)
        if not p.origin_pop_threshold.enabled:
            return []
        return [
            ThresholdFilter(
                cls._CELL_POPULATION_ATTR, p.origin_pop_threshold, round_value=True
            )
        ]

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        """Row-contract ``derive``: the ``derive_columnar`` decision tree —
        the grid origin model and the legacy walk already return row batches;
        the vectorized street walk materializes its columns. One emit source,
        so row/columnar parity is by construction (plan P5, decision D3)."""
        batch = self.derive_columnar(ctx, upstreams)
        if isinstance(batch, CuratedWriteBatch):
            return batch
        return batch.materialize()

    def derive_columnar(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch | ColumnarCuratedBatch:
        """Columnar ``derive`` (plan P5): identical decision tree, but the
        vectorized street walk returns its columns instead of materializing
        pydantic rows. Non-columnar branches (the ``grid`` origin model, the
        grid origin model) returns the row batch — the runner handles both
        forms."""

        params = SamplePointLoaderParams.model_validate(ctx.params)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))
        grid_cells = list(self._load_grid_cells(upstreams["raster_grid"]))
        cell_pop = self._load_cell_population(upstreams["raster_grid"])
        if not grid_cells:
            raise ValueError(
                "SamplePointLoader: upstream 'raster_grid' loader "
                "produced zero features; cannot emit containment "
                "relationships. Verify RasterGridLoader applied successfully."
            )
        if params.origin_model == "grid":
            network_crs = self._network_target_crs(upstreams["network"])
            reprojected = self._reproject_cells(
                grid_cells, params.grid_crs, network_crs
            )
            grid_region_prepared = self._analysis_region_prepared(
                upstreams, params.analysis_region_record_ref, network_crs
            )
            return self._emit_grid_origins(
                ctx, feature_type_id, reprojected, cell_pop, grid_region_prepared
            )
        return self._derive_street_arrayops_columnar(
            ctx, params, feature_type_id, grid_cells, cell_pop, upstreams
        )

    def _derive_street_arrayops_columnar(
        self,
        ctx: LoaderContext,
        params: SamplePointLoaderParams,
        feature_type_id: FeatureTypeId,
        grid_cells: list[tuple[Any, str, BaseGeometry]],
        cell_pop: dict[Any, float],
        upstreams: dict[str, Any],
    ) -> ColumnarCuratedBatch:
        """Vectorized ``street_sample_points`` walk (plan P3, decisions D3/D5).

        Reads the network GeoParquet directly — the osmnx graph is never
        rebuilt in this loader — and replaces the per-point Python loop with
        array operations. Physical outputs (point set, geometry, containment,
        populations, endpoint measures) are exact-parity with the legacy walk;
        the ``point_index`` counter follows this walk's deterministic
        parquet-row order rather than the graph's adjacency order, which is
        the one-time id re-key covered by ``impl_version="2"``.

        Legacy-equivalent semantics, in the legacy order:

        - zero-length / unreconstructable edges are skipped BEFORE reciprocal
          dedup, so they never claim an undirected key;
        - reciprocal collapse keeps the direction whose source node first
          appears in the edges table — exactly the direction the rebuilt
          graph's node-grouped ``edges()`` walk sees first (verified
          0/34,143 pairs off on the Las Palmas artifact);
        - per-point distances are exact multiples ``k * interval_m`` (the
          legacy accumulator converges to the same set — end-of-edge point
          included only when the length is an exact multiple);
        - the point counter advances for EVERY walk position before any
          filter, so toggling a filter never renumbers survivors;
        - filters run analysis-clip -> highway exclusion -> dedup -> open-space
          -> containment -> grid-clip, with dedup before open-space so a consumed
          junction point still shadows its duplicates, and the highway exclusion
          before dedup because legacy never creates those points.
        """
        import time

        import numpy as np
        import pandas as pd
        import shapely as sh
        from shapely.strtree import STRtree

        from ghsci.loaders.builtins._network_result import load_network_tables

        stage_started = time.perf_counter()
        stages: dict[str, float] = {}
        counts_by_stage: dict[str, int] = {}

        def mark(stage: str, count: int | None = None) -> None:
            nonlocal stage_started
            now = time.perf_counter()
            stages[stage] = round(now - stage_started, 6)
            stage_started = now
            if count is not None:
                counts_by_stage[stage] = count

        # Canonical tables rather than raw parquet paths. Measured on a
        # 176k-node / 497k-edge artifact: 177.8 ms / +0 MB against 217.3 ms /
        # +98 MB for reading the files here, and 0.1 ms once cached — which is
        # what the N accessibility producers sharing one worker actually pay.
        # It also validates the edge CRS against the sentinel, which reading
        # the paths does not. Both forms were verified to describe the same
        # network exactly (ids, coordinates and edge geometry) before the
        # switch; see bench/bench_network_source.py.
        tables = load_network_tables(upstreams["network"])
        network_crs = tables.target_crs
        edges_gdf = tables.edges
        # `nodes` carries x/y and deliberately NOT a Point geometry column —
        # not materialising 176k shapely objects is most of the memory win.
        nodes_xy = tables.nodes.set_index("osmid")[["x", "y"]]
        mark("network_load", len(edges_gdf))

        u_all = edges_gdf["u"].to_numpy()
        v_all = edges_gdf["v"].to_numpy()
        key_all = edges_gdf["key"].to_numpy()
        geoms = edges_gdf.geometry.to_numpy()
        highway_all = (
            edges_gdf["highway"].to_numpy() if "highway" in edges_gdf.columns else None
        )
        if params.exclude_highways and highway_all is None:
            raise ValueError(
                "SamplePointLoader: this methodology keeps trunk roads out of the "
                "sample points, which needs the kind of each street, and the street "
                "network on file does not record it. Re-apply the project so the "
                "network is built again."
            )

        # Straight-line synthesis for edges without stored geometry; an
        # edge whose endpoint coordinates are missing is skipped (the v0
        # per-object walker returned ``None`` for it).
        missing_geom = np.array([g is None for g in geoms], dtype=bool)
        if missing_geom.any():
            mu = nodes_xy.reindex(u_all[missing_geom])
            mv = nodes_xy.reindex(v_all[missing_geom])
            # A missing endpoint is NaN after the reindex, where the previous
            # geometry-backed read produced None — same condition, same skip.
            have_nodes = (mu.notna().all(axis=1) & mv.notna().all(axis=1)).to_numpy()
            synth = np.full(missing_geom.sum(), None, dtype=object)
            if have_nodes.any():
                coords = np.stack(
                    [
                        mu.to_numpy()[have_nodes],
                        mv.to_numpy()[have_nodes],
                    ],
                    axis=1,
                )
                synth[have_nodes] = sh.linestrings(coords)
            geoms = geoms.copy()
            geoms[missing_geom] = synth

        usable = np.array([g is not None for g in geoms], dtype=bool)
        lengths = np.zeros(len(geoms))
        lengths[usable] = sh.length(geoms[usable])
        # Zero-length (and unreconstructable) edges are dropped BEFORE the
        # reciprocal dedup so they never claim an undirected key (legacy
        # skips them before ``seen_edges`` registration).
        usable &= lengths > 0
        u_all, v_all, key_all = u_all[usable], v_all[usable], key_all[usable]
        geoms, lengths = geoms[usable], lengths[usable]
        if highway_all is not None:
            highway_all = highway_all[usable]

        # Reciprocal collapse with the legacy direction rule: the rebuilt
        # graph inserts nodes on first edge reference, so the pair's winner is
        # the direction whose source node appears first in the edges table
        # (NOT the nodes table — empirically verified against graph.edges()).
        interleaved = np.empty(2 * len(u_all), dtype=u_all.dtype)
        interleaved[0::2] = u_all
        interleaved[1::2] = v_all
        codes, _uniques = pd.factorize(interleaved)
        rank_u = codes[0::2]
        rank_v = codes[1::2]
        preferred = rank_u <= rank_v
        lo = np.where(preferred, u_all, v_all)
        hi = np.where(preferred, v_all, u_all)
        order = np.lexsort((np.arange(len(u_all)), ~preferred))
        dup_sorted = (
            pd.DataFrame({"lo": lo[order], "hi": hi[order], "key": key_all[order]})
            .duplicated(keep="first")
            .to_numpy()
        )
        keep_rows = np.sort(order[~dup_sorted])
        u_e, v_e = u_all[keep_rows], v_all[keep_rows]
        geoms, lengths = geoms[keep_rows], lengths[keep_rows]
        if highway_all is not None:
            highway_all = highway_all[keep_rows]

        interval = float(params.interval_m)
        counts = np.floor(lengths / interval).astype(np.int64) + 1
        total = int(counts.sum())
        edge_of_point = np.repeat(np.arange(len(geoms)), counts)
        starts = np.concatenate(([0], np.cumsum(counts)[:-1]))
        within = np.arange(total) - np.repeat(starts, counts)
        dists = within * interval
        pts = sh.line_interpolate_point(geoms[edge_of_point], dists)

        # Endpoint arc-length measures per edge (v0 semantics: missing node
        # coordinates fall back to (0, length), geometry assumed u->v in that
        # rare defensive case).
        # Points built only for the endpoints actually used, from x/y; the
        # canonical node table carries no geometry column by design.
        u_pts = np.full(len(u_e), None, dtype=object)
        v_pts = np.full(len(v_e), None, dtype=object)
        u_values, v_values, have_uv = _endpoint_coordinate_arrays(nodes_xy, u_e, v_e)
        if have_uv.any():
            u_pts[have_uv] = sh.points(u_values[have_uv])
            v_pts[have_uv] = sh.points(v_values[have_uv])
        llp_u = np.zeros(len(geoms))
        llp_v = lengths.copy()
        if have_uv.any():
            llp_u[have_uv] = sh.line_locate_point(geoms[have_uv], u_pts[have_uv])
            llp_v[have_uv] = sh.line_locate_point(geoms[have_uv], v_pts[have_uv])
        n1_dist = np.abs(dists - llp_u[edge_of_point])
        n2_dist = np.abs(dists - llp_v[edge_of_point])
        if params.integer_offsets:
            # Half to even, as PostgreSQL's ``::int`` on a double.
            n1_dist, n2_dist = np.rint(n1_dist), np.rint(n2_dist)
        mark("edge_prepare_interpolate", total)

        # The walk-position counter: assigned to EVERY point before any
        # filter (the legacy invariant that keeps survivor ids stable across
        # filter toggles).
        point_index = np.arange(total)
        keep = np.ones(total, dtype=bool)

        # 1. Analysis-region origin clip (legacy ``urban_sample_points``).
        region_polygon_4326 = (
            self._load_region_polygon(
                upstreams["region"], params.analysis_region_record_ref
            )
            if params.analysis_region_record_ref is not None
            else None
        )
        if region_polygon_4326 is not None:
            region_metric = _reproject_to(
                region_polygon_4326, src_crs="EPSG:4326", dst_crs=network_crs
            )
            sh.prepare(region_metric)
            keep &= sh.covers(region_metric, pts)
        mark("analysis_clip", int(np.count_nonzero(keep)))

        # 1b. Highway exclusion (legacy generates no points on these edges at all,
        # so they take part in no dedup below). A mask on the walk, not a cut of
        # the edges: the counter above must not move.
        if params.exclude_highways:
            on_excluded = (
                pd.Series(highway_all).isin(params.exclude_highways).to_numpy()
            )
            keep &= ~on_excluded[edge_of_point]
            mark("highway_exclusion", int(np.count_nonzero(keep)))

        # 2. Coincident-junction dedup: mm-rounded, first-wins in walk order
        # among clip survivors — BEFORE open-space, so a junction point
        # consumed by dedup still shadows its duplicates even when it is
        # itself dropped later (legacy sequence).
        if params.dedup_coincident:
            surv = np.flatnonzero(keep)
            rx = np.round(sh.get_x(pts[surv]), 3)
            ry = np.round(sh.get_y(pts[surv]), 3)
            dup = pd.DataFrame({"x": rx, "y": ry}).duplicated(keep="first").to_numpy()
            keep[surv[dup]] = False
        mark("deduplicate", int(np.count_nonzero(keep)))

        # 3. Open-space exclusion (boundary-inclusive ``intersects``).
        if params.exclude_open_space:
            os_polys = self._open_space_surface(params, upstreams, network_crs)
            if os_polys:
                os_tree = STRtree(os_polys)
                surv = np.flatnonzero(keep)
                hit_pt, _hit_poly = os_tree.query(pts[surv], predicate="intersects")
                keep[surv[np.unique(hit_pt)]] = False
        mark("open_space_filter", int(np.count_nonzero(keep)))

        # 4. Containment: cells reprojected in ONE coordinate pass, then the
        # ``_covering_cells`` kernel (STRtree prefilter + ``covers`` verify,
        # lowest cell index wins).

        cell_ids = [cell_id for cell_id, _ref, _poly in grid_cells]
        cell_geoms_src = np.array(
            [poly for _id, _ref, poly in grid_cells], dtype=object
        )
        exact_boxes = self._exact_cell_boxes(upstreams["raster_grid"], network_crs)
        if exact_boxes is not None:
            # The grid loader stamped each cell's own box in this CRS (methodology
            # ``cell_bounds="lattice"``): legacy's polygon bit for bit, so a point within a
            # millimetre of an edge goes where legacy's ``ST_Intersects`` puts it, not
            # where the footprint's projection round trip does.
            cell_geoms = exact_boxes
        elif params.grid_crs != network_crs:
            from ghsci.spatial.geo import _transformer

            tf = _transformer(params.grid_crs, network_crs)
            coords = sh.get_coordinates(cell_geoms_src)
            new_coords = np.column_stack(tf.transform(coords[:, 0], coords[:, 1]))
            cell_geoms = sh.set_coordinates(cell_geoms_src.copy(), new_coords)
        else:
            cell_geoms = cell_geoms_src
        surv = np.flatnonzero(keep)
        container = np.full(total, -1, dtype=np.int64)
        if surv.size:
            container[surv] = self._covering_cells(pts[surv], cell_geoms)

        # 5. Grid clip: drop points no cell covers (needs ``container``).
        if params.clip_to_grid_cells:
            keep &= container >= 0
        mark("grid_containment", int(np.count_nonzero(keep)))

        # 6. Population policy before serialization.  The generic runner filter
        # remains as a correctness backstop, but doing the same decision here
        # avoids UUID5, WKB, dict, and relationship construction for origins it
        # will inevitably discard.  On Rome this removes ~238k objects before
        # the most allocation-heavy part of the loader.
        threshold = params.origin_pop_threshold
        if threshold.enabled and threshold.value is not None:
            before_population = int(np.count_nonzero(keep))
            survivors = np.flatnonzero(keep)
            cell_known = np.fromiter(
                (cell_id in cell_pop for cell_id in cell_ids),
                dtype=bool,
                count=len(cell_ids),
            )
            cell_population = np.fromiter(
                (float(cell_pop.get(cell_id, 0.0)) for cell_id in cell_ids),
                dtype=np.float64,
                count=len(cell_ids),
            )
            survivor_cells = container[survivors]
            has_cell = survivor_cells >= 0
            known = np.zeros(survivors.size, dtype=bool)
            populations = np.zeros(survivors.size, dtype=np.float64)
            known[has_cell] = cell_known[survivor_cells[has_cell]]
            populations[has_cell] = cell_population[survivor_cells[has_cell]]
            population_keep = np.full(
                survivors.size, threshold.on_missing == "keep", dtype=bool
            )
            population_keep[known] = np.round(populations[known]) >= float(
                threshold.value
            )
            keep[survivors[~population_keep]] = False
            if before_population and not keep.any():
                # Two different failures land here and the fix differs, so say
                # which one happened — but say it to an operator, not to someone
                # who has read this file. No internal class or field names: the
                # person reading this configured a city, not a loader.
                if not known.any():
                    raise ValueError(
                        "No population data for this area: "
                        f"0 of {len(cell_ids):,} grid cells have a population "
                        f"value, so all {before_population:,} sample points "
                        "were dropped. Check the project's population dataset "
                        "covers this region."
                    )
                observed = float(np.max(populations[known]))
                raise ValueError(
                    f"All {before_population:,} sample points were dropped: no "
                    f"grid cell has at least {threshold.value} people (the most "
                    f"populated has {observed:.1f}). Lower the minimum "
                    "population for sample points, or turn it off."
                )
        mark("population_filter", int(np.count_nonzero(keep)))

        # Emit only final survivors: expensive object encoding is deliberately
        # downstream of every spatial and population predicate.
        from ghsci.loaders.columnar import (
            ColumnarFeatures,
            ColumnarRelationships,
        )

        kept = np.flatnonzero(keep)
        # Keep compact binary WKB through the Arrow boundary. Hex doubles the
        # geometry payload and creates one large Python string per point.
        wkbs = sh.to_wkb(pts[kept], hex=False)
        col_ids: list[Any] = []
        col_wkb: list[bytes] = []
        col_ref: list[str] = []
        rel_parent: list[Any] = []
        rel_child: list[int] = []
        for j, k in enumerate(kept):
            source_record_ref = (
                f"{params.source_record_ref_prefix}_{point_index[k]:08d}"
            )
            cidx = int(container[k])
            wkb = wkbs[j]
            col_ids.append(
                feature_id_for(feature_type_id, ctx.source_id, source_record_ref)
            )
            # Metric network CRS, NOT 4326 — the sample_point CRS contract
            # (see the legacy walk's comment).
            col_wkb.append(bytes(wkb))
            col_ref.append(source_record_ref)
            if cidx >= 0:
                rel_parent.append(cell_ids[cidx])
                rel_child.append(j)
        features_col = ColumnarFeatures(
            ids=col_ids,
            geometry_wkb=col_wkb,
            source_record_ref=col_ref,
            attributes_json=_SamplePointAttributes(
                kept=kept,
                edge_of_point=edge_of_point,
                u=u_e,
                v=v_e,
                point_index=point_index,
                n1_dist=n1_dist,
                n2_dist=n2_dist,
                container=container,
                cell_ids=cell_ids,
                cell_pop=cell_pop,
            ),
            feature_type_id=feature_type_id,
            type_slug="sample_point",
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            valid_from=ctx.started_at,
        )
        relationships_col = ColumnarRelationships(
            parent_ids=rel_parent,
            child_idx=np.asarray(rel_child, dtype=np.int64),
            relationship_kind="spatial_containment",
            derived_from_ingestion_run_id=ctx.ingestion_run_id,
            valid_from=ctx.started_at,
        )
        mark("encode", len(col_ids))
        return ColumnarCuratedBatch(
            features=features_col,
            relationships=relationships_col,
            details_json={
                "performance": {
                    "pipeline": "street_sample_points_columnar_v3",
                    "stages_seconds": stages,
                    "counts": counts_by_stage,
                    "features": len(col_ids),
                    "relationships": len(rel_parent),
                }
            },
            materialize_applied_rows=False,
            preapplied_filter_identities=preapplied_filter_identities(
                self.build_filters(ctx.params)
            ),
        )

    def _emit_grid_origins(
        self,
        ctx: LoaderContext,
        feature_type_id: FeatureTypeId,
        reprojected_cells: list[tuple[Any, str, BaseGeometry]],
        cell_pop: dict[Any, float],
        analysis_region_prepared: Any | None = None,
    ) -> CuratedWriteBatch:
        """``origin_model="grid"``: emit one origin per grid cell at its
        centroid (in the network's metric CRS, like every other sample
        point), with a 1:1 ``spatial_containment`` edge back to its cell.

        The sample point's identity is keyed off the cell's stable
        ``source_record_ref`` so re-applies are deterministic and a
        cell maps to the same origin id across runs. The centroid is
        taken in network CRS (the polygons are already reprojected), so
        the accessibility indicators snap it to the graph exactly as they do
        an edge-walk point — no downstream code distinguishes the two
        origin models."""
        features: list[FeatureWrite] = []
        relationships: list[RelationshipWrite] = []
        for cell_id, cell_ref, polygon in reprojected_cells:
            if polygon.is_empty:
                continue
            centroid = polygon.centroid
            # Clip origins to the unbuffered analysis region (legacy parity):
            # a buffer-only cell's centroid falls outside it.
            if (
                analysis_region_prepared is not None
                and not analysis_region_prepared.covers(centroid)
            ):
                continue
            source_record_ref = f"gc_{cell_ref}"
            feature_id = feature_id_for(
                feature_type_id, ctx.source_id, source_record_ref
            )
            features.append(
                FeatureWrite(
                    id=feature_id,
                    feature_type_id=feature_type_id,
                    type_slug="sample_point",
                    source_id=ctx.source_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    geometry_wkb_hex=wkb_hex(centroid),
                    name=None,
                    source_record_ref=source_record_ref,
                    attributes_json={
                        "origin_model": "grid",
                        "grid_cell_ref": cell_ref,
                        # Stamp the cell's population so the origin threshold (Filter
                        # phase) applies under the grid model too, not just edge-walk.
                        **(
                            {self._CELL_POPULATION_ATTR: cell_pop[cell_id]}
                            if cell_id in cell_pop
                            else {}
                        ),
                    },
                    valid_from=ctx.started_at,
                )
            )
            relationships.append(
                RelationshipWrite(
                    parent_feature_id=cell_id,
                    child_feature_id=feature_id,
                    relationship_kind="spatial_containment",
                    derived_from_ingestion_run_id=ctx.ingestion_run_id,
                    valid_from=ctx.started_at,
                )
            )
        return CuratedWriteBatch(features=features, relationships=relationships)

    def _network_target_crs(self, network_result: LoaderRunResult) -> str:
        """Read the network's metric CRS from the sentinel without rebuilding
        the graph (used by the ``grid`` origin model, which needs only the CRS)."""
        from ghsci.loaders.builtins._network_result import read_network_target_crs

        return read_network_target_crs(network_result)

    def _reproject_cells(
        self,
        grid_cells: list[tuple[Any, str, BaseGeometry]],
        grid_crs: str,
        network_crs: str,
    ) -> list[tuple[Any, str, BaseGeometry]]:
        """Reproject each ``(cell_id, ref, polygon)`` from ``grid_crs`` into the
        network's metric CRS. A no-op when the CRSes match (pyproj short-circuits
        identity transforms). Shared by both origin models."""
        return [
            (
                cell_id,
                cell_ref,
                _reproject_to(polygon, src_crs=grid_crs, dst_crs=network_crs),
            )
            for cell_id, cell_ref, polygon in grid_cells
        ]

    def _load_grid_cells(
        self, grid_result: LoaderRunResult
    ) -> Iterable[tuple[Any, str, BaseGeometry]]:
        """Yield ``(grid_cell_id, source_record_ref, polygon)`` triples
        from the upstream RasterGridLoader's applied features. The
        ``source_record_ref`` (e.g. ``px_12_34``) is the cell's stable,
        raster-global identity — the ``grid`` origin model keys each
        cell-centroid sample point off it so re-applies are
        deterministic."""
        feats = grid_result.applied.get("features", [])
        for feat in feats:
            if feat.type_slug != "grid_cell":
                continue
            polygon = decode_wkb_hex(feat.geometry_wkb_hex)
            yield feat.id, feat.source_record_ref, polygon

    @staticmethod
    def _exact_cell_boxes(grid_result: LoaderRunResult, network_crs: str) -> Any:
        """The upstream cells' stamped boxes in ``network_crs``, in ``_load_grid_cells``'
        order, or ``None`` when there are none (or not for every cell)."""
        from ghsci.spatial.cell_bounds import exact_cell_polygons

        return exact_cell_polygons(
            [
                feat.attributes_json
                for feat in grid_result.applied.get("features", [])
                if feat.type_slug == "grid_cell"
            ],
            network_crs,
        )

    def _load_cell_population(self, grid_result: LoaderRunResult) -> dict[Any, float]:
        """``{grid_cell_id: population_total}`` from the upstream grid's
        OBSERVATIONS — the curated contract for a cell's population.

        RasterGridLoader also stamps the value onto ``attributes_json``, but that
        is a convenience for its own Filter phase, not a contract: canonical mode
        (ADR 0002 — cell content must be dataset- and vintage-independent)
        deliberately omits it. Reading the stamp here made this loader's result
        depend on grid mode, and dropped 100% of origins for every canonical
        project. Cells whose value is null (``nodata_policy="missing"``) are
        omitted: such an origin carries no ``cell_population`` and an enabled
        threshold's ``on_missing`` decides it.

        Keyed on the fixed ``population_total`` v1 curated-population contract
        (CLAUDE.md)."""
        out: dict[Any, float] = {}
        for obs in grid_result.applied.get("observations", []):
            if obs.attribute_key != "population_total":
                continue
            if obs.value_numeric is not None:
                out[obs.feature_id] = float(obs.value_numeric)
        return out

    def _open_space_surface(
        self,
        params: SamplePointLoaderParams,
        upstreams: dict[str, Any],
        network_crs: str,
    ) -> list[BaseGeometry]:
        """The polygons ``exclude_open_space`` keeps points out of, in the network CRS."""
        if params.open_space_surface == "all_areas":
            from ghsci.loaders.builtins import _upstreams
            from ghsci.loaders.builtins.open_space import all_areas_of_open_space

            return all_areas_of_open_space(
                _upstreams.require_osm_asset(
                    upstreams["osm"],
                    kind="standardized",
                    loader_name="SamplePointLoader",
                ),
                _upstreams.region_polygon(
                    upstreams["region"],
                    params.region_record_ref,
                    loader_name="SamplePointLoader",
                ),
                network_crs,
            )
        open_space_result = upstreams.get("open_space")
        if open_space_result is None:
            raise ValueError(
                "SamplePointLoader: exclude_open_space=True requires the "
                "'open_space' upstream loader in the apply chain."
            )
        return [
            _reproject_to(polygon, src_crs="EPSG:4326", dst_crs=network_crs)
            for polygon in self._load_open_space_polygons(open_space_result)
        ]

    def _load_open_space_polygons(
        self, open_space_result: LoaderRunResult
    ) -> Iterable[BaseGeometry]:
        """Yield the upstream ``open_space`` polygons (canonical EPSG:4326)
        from OpenSpaceLoader's applied features — the exclusion surface for
        ``exclude_open_space`` (mirrors ``_load_grid_cells``)."""
        for feat in open_space_result.applied.get("features", []):
            if feat.type_slug != "open_space":
                continue
            yield decode_wkb_hex(feat.geometry_wkb_hex)

    def _load_region_polygon(
        self, region_result: LoaderRunResult, record_ref: str
    ) -> BaseGeometry:
        """Polygon (canonical EPSG:4326) of the upstream region feature whose
        ``source_record_ref == record_ref`` (e.g. ``project_region``). Used to
        clip origins to the unbuffered analysis region.

        Fails closed: a configured ``record_ref`` that resolves to nothing is a
        broken upstream reference, and returning ``None`` here used to be
        indistinguishable from "no clip configured" — the run would silently
        proceed with buffered origins outside the analysis region polluting
        every downstream indicator. Configured-but-missing must stop the run.
        """
        for feat in region_result.applied.get("features", []):
            if feat.type_slug == "region" and feat.source_record_ref == record_ref:
                return decode_wkb_hex(feat.geometry_wkb_hex)
        raise ValueError(
            f"analysis_region_record_ref={record_ref!r} is configured but no "
            "region feature with that source_record_ref exists upstream — "
            "refusing to run unclipped. Fix the reference or remove the "
            "setting to disable clipping explicitly."
        )

    def _analysis_region_prepared(
        self,
        upstreams: dict[str, Any],
        record_ref: str | None,
        network_crs: str,
    ) -> Any | None:
        """Prepared analysis-region polygon (in ``network_crs``) for fast
        ``covers()`` origin clipping, or ``None`` only when no clip is
        configured. A configured-but-unresolvable region raises in
        ``_load_region_polygon`` (fail closed). The region polygon is canonical
        EPSG:4326; reproject into the network's metric CRS where sample points
        live."""
        if record_ref is None:
            return None
        region_polygon_4326 = self._load_region_polygon(upstreams["region"], record_ref)
        from shapely.prepared import prep

        return prep(
            _reproject_to(region_polygon_4326, src_crs="EPSG:4326", dst_crs=network_crs)
        )

    @staticmethod
    def _covering_cells(points: Any, cell_geoms: Any) -> Any:
        """For each point, the LOWEST index of a cell that ``covers`` it, -1
        when none does. The containment kernel of the vectorized derive path,
        extracted so its two contracts stay unit-testable against production
        code: ``covers`` (boundary-inclusive — ``contains`` orphaned points
        landing exactly on a cell edge), and lowest-index tie-break ("first
        cell wins", deterministic across re-applies regardless of STRtree's
        internal order — the lexsort provides it).

        ``points`` and ``cell_geoms`` are shapely object arrays; the STRtree
        'intersects' query is the fast prefilter, elementwise ``covers`` the
        authoritative verify.
        """
        import numpy as np
        import shapely as sh
        from shapely.strtree import STRtree

        out = np.full(len(points), -1, dtype=np.int64)
        if not len(points) or not len(cell_geoms):
            return out
        pt_i, cell_i = STRtree(cell_geoms).query(points, predicate="intersects")
        if len(pt_i):
            pair_order = np.lexsort((cell_i, pt_i))
            pt_s, cell_s = pt_i[pair_order], cell_i[pair_order]
            ok = sh.covers(cell_geoms[cell_s], points[pt_s])
            pt_ok, cell_ok = pt_s[ok], cell_s[ok]
            if len(pt_ok):
                first = np.ones(len(pt_ok), dtype=bool)
                first[1:] = pt_ok[1:] != pt_ok[:-1]
                out[pt_ok[first]] = cell_ok[first]
        return out


# ---------------------------------------------------------------------
# CRS reprojection helper.
# ---------------------------------------------------------------------


def _reproject_to(geom: BaseGeometry, *, src_crs: str, dst_crs: str) -> BaseGeometry:
    """Reproject a shapely geometry (delegates to the shared ``_geo.reproject``
    — the single general-reproject impl)."""
    from ghsci.spatial.geo import reproject

    return reproject(geom, src_crs=src_crs, dst_crs=dst_crs)  # type: ignore[no-any-return]


__all__ = [
    "SamplePointExpectations",
    "SamplePointLoader",
    "SamplePointLoaderParams",
]
