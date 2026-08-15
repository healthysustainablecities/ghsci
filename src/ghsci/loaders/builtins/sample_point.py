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
from collections.abc import Iterable
from typing import Any, Literal, cast
from uuid import UUID

import shapely.geometry
import shapely.ops
import shapely.wkb
from pydantic import BaseModel, ConfigDict, field_validator
from shapely.geometry.base import BaseGeometry

from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.builtins._upstreams import decode_wkb_hex
from ghsci.loaders.columnar import ColumnarCuratedBatch
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.filters import FeatureFilter, ThresholdFilter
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
    ``street_network.origin_model``). ``street_sample_points`` (default)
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
    node). Legacy GHSCI v0 parity (``_07_locate_origins_destinations``'s
    ``DELETE … st_equals``); opt-in like ``clip_to_grid_cells`` so the modern
    default leaves every interpolated point in place."""

    exclude_open_space: bool = False
    """When ``True``, drop sample points whose geometry intersects an upstream
    ``open_space`` feature (points along paths *through* parks are not
    residential origins). Legacy GHSCI v0 parity
    (``_07_locate_origins_destinations`` ``DELETE … USING open_space_areas …
    ST_Intersects``); opt-in like the other legacy filters.

    Scope note: v2's ``OpenSpaceLoader`` emits **public** areas of open space
    only, while legacy's ``open_space_areas`` table also carries not-public and
    linear branches — so this filter reproduces the legacy step over the public
    surface (the accessibility-relevant one), not byte-exactly. Measured on Las
    Palmas the residual is immaterial; revisit only if a parity run proves
    otherwise."""

    origin_pop_threshold: Threshold = Threshold()
    """Minimum population of an origin's containing grid cell. Applied in the
    ingestion Filter phase: origins whose cell holds fewer than ``value`` people
    are dropped, so accessibility is not sampled where it is uncertain anyone
    lives. Compared against ``round(cell_population)`` (whole-person counts).
    The loader param defaults to disabled; ``SamplePointsConfig.origin_pop_threshold``
    (the project-config default) enables it at 1.0 for the standard accessibility
    contract."""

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
    upstream_loaders=["region", "network", "raster_grid", "open_space"],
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
        ``"drop"`` — no known population can't meet a min-population gate)."""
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
        ``GHSCI_LEGACY_EMIT=1`` walk) return the row batch — the runner
        handles both forms."""
        import os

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
        if os.environ.get("GHSCI_LEGACY_EMIT") == "1":
            _LOG.info("sample_points: GHSCI_LEGACY_EMIT=1 -> legacy graph walk")
            return self._derive_street_legacy(
                ctx, params, feature_type_id, grid_cells, cell_pop, upstreams
            )
        return self._derive_street_arrayops_columnar(
            ctx, params, feature_type_id, grid_cells, cell_pop, upstreams
        )

    def _derive_street_legacy(
        self,
        ctx: LoaderContext,
        params: SamplePointLoaderParams,
        feature_type_id: FeatureTypeId,
        grid_cells: list[tuple[Any, str, BaseGeometry]],
        cell_pop: dict[Any, float],
        upstreams: dict[str, Any],
    ) -> CuratedWriteBatch:
        """The original per-edge/per-point graph walk — retained verbatim as
        the parity oracle and the ``GHSCI_LEGACY_EMIT=1`` runtime fallback
        (plan decision D1). New behaviour goes in ``_derive_street_arrayops_columnar``;
        this body changes only if the *method* changes."""
        # ``street_sample_points`` walks canonical edge rows directly. It does
        # not need OSMnx/NetworkX: endpoint coordinates live in the node table
        # and true polylines live in the edge table.
        # Codex slice-10.1 review #1 (HIGH) + round-2 #1 (HIGH): the network is
        # in its target_crs (metric, typ. EPSG:3857); the grid is in
        # ``params.grid_crs`` (typ. EPSG:4326). Reproject the grid cells INTO
        # the network CRS so containment runs in a single coordinate space
        # (a no-op when the CRSes match — pyproj short-circuits identity).
        network = self._load_network_graph(upstreams["network"])
        table_native = hasattr(network, "target_crs")
        if table_native:
            network_crs = str(network.target_crs)
            node_xy = {
                row.osmid: (float(row.x), float(row.y))
                for row in network.nodes.itertuples(index=False)
            }
            edge_rows = (
                (row.u, row.v, row.key, row.geometry)
                for row in network.edges.itertuples(index=False)
            )
        else:
            # Compatibility seam for synthetic tests and explicit legacy
            # callers. Production artifact loading always returns tables.
            from ghsci.spatial.network_io import network_crs as _net_crs

            network_crs = _net_crs(network)
            node_xy = None
            edge_rows = (
                (u, v, key, data)
                for u, v, key, data in network.edges(keys=True, data=True)
            )
        reprojected = self._reproject_cells(grid_cells, params.grid_crs, network_crs)

        # Analysis-region origin clip (legacy ``urban_sample_points``): the network
        # spans the buffered acquisition region, so origins must be clipped to the
        # unbuffered analysis region or buffer points pollute reported indicators.
        analysis_region_prepared = self._analysis_region_prepared(
            upstreams, params.analysis_region_record_ref, network_crs
        )

        # Open-space exclusion (legacy ``DELETE … USING open_space_areas``):
        # polygons are canonical EPSG:4326 (like grid cells) → reproject into
        # the network CRS where sample points live. Only loaded when enabled so
        # the knob costs nothing off and the upstream result is not required
        # by direct-derive callers that never enable it.
        open_space_polygons: list[BaseGeometry] = []
        open_space_tree: Any | None = None
        if params.exclude_open_space:
            open_space_result = upstreams.get("open_space")
            if open_space_result is None:
                raise ValueError(
                    "SamplePointLoader: exclude_open_space=True requires the "
                    "'open_space' upstream loader in the apply chain."
                )
            open_space_polygons = [
                _reproject_to(polygon, src_crs="EPSG:4326", dst_crs=network_crs)
                for polygon in self._load_open_space_polygons(open_space_result)
            ]
            if open_space_polygons:
                from shapely.strtree import STRtree

                open_space_tree = STRtree(open_space_polygons)

        cell_polygons = [(cell_id, polygon) for cell_id, _ref, polygon in reprojected]
        # Build an STRtree over the reprojected cell polygons for
        # fast O(log n) point-in-polygon queries. Replaces the
        # previous O(n × m) linear scan: a typical city has ~1M
        # sample points × ~10k grid cells = 10B containment ops
        # without the index; with STRtree it drops to ~10M ops
        # (~1000× speedup at city scale, negligible difference at
        # the test scale). Same primitive M8 slice 5 OpenSpaceLoader
        # uses for cluster connectivity.
        cell_tree = self._build_cell_tree(cell_polygons)

        # Walk edges; emit sample points at fixed metric interval.
        # We use a fresh deterministic source_record_ref per point
        # so re-applies retire-and-replace cleanly.
        features: list[FeatureWrite] = []
        relationships: list[RelationshipWrite] = []

        # Dedup of geometrically-coincident junction points (legacy v0
        # ``_07_locate_origins_destinations`` ``DELETE … st_equals``): edges that
        # share a start node each emit a point at that node's coordinates. The
        # seen-set drops the duplicates (legacy regime only; opt-in like
        # ``clip_to_grid_cells``). Rounded to mm to coalesce float noise.
        seen_coords: set[tuple[float, float]] = set()

        # Collapse reciprocal edges: an osmnx ``MultiDiGraph`` stores every
        # two-way street as BOTH ``u→v`` and ``v→u`` (pedestrian networks are
        # 100% reciprocal). Walking ``graph.edges()`` directed would sample each
        # physical street twice (~2x the sample points, e.g. Las Palmas 69k vs
        # legacy 34k). Sample each segment ONCE by skipping an undirected pair
        # already walked. Keyed on ``(frozenset((u, v)), key)`` so a genuine
        # parallel edge (same direction, different key) is kept while the
        # reciprocal (opposite direction, same key) is dropped. Always on — this
        # is correct for every profile (routing stays undirected regardless) and
        # is a sampling-grain fix, not a method choice, so not a config switch.
        seen_edges: set[tuple[frozenset[Any], Any]] = set()

        point_index = 0
        for u, v, _key, edge_payload in edge_rows:
            if table_native:
                edge_geom = self._table_edge_geometry(node_xy, u, v, edge_payload)
            else:
                edge_geom = self._edge_geometry(network, u, v, edge_payload)
            if edge_geom is None or edge_geom.length == 0:
                continue
            undirected_key = (frozenset((u, v)), _key)
            if undirected_key in seen_edges:
                continue
            seen_edges.add(undirected_key)
            # Project the two endpoint nodes onto the edge geometry ONCE per edge.
            # ``project`` returns the along-edge arc length of each endpoint (0 or
            # length, robust to OSMnx storing the geometry reversed vs u→v) — the
            # legacy ``ST_LineLocatePoint`` of n1/n2. Per-point offsets are the
            # absolute difference against the sample point's own along-edge
            # distance (legacy ``ST_LineSubstring(LEAST/GREATEST(...))``).
            if table_native:
                llp_u, llp_v = self._table_endpoint_measures(node_xy, u, v, edge_geom)
            else:
                llp_u, llp_v = self._endpoint_measures(network, u, v, edge_geom)
            for sub_point, dist_along in self._walk_edge(edge_geom, params.interval_m):
                # Assign the id from the absolute walk-position and advance
                # the counter for EVERY sub-point, before the clip/dedup decision
                # below. If the counter only advanced for kept points, toggling
                # clip_to_grid_cells / dedup_coincident would shift every
                # following point's source_record_ref (and thus its deterministic
                # feature_id), breaking scenario replay across a flag change.
                current_index = point_index
                point_index += 1
                # Clip origins to the unbuffered analysis region (legacy
                # ``urban_sample_points``). After the index increment so a
                # clipped point still advances the deterministic id counter
                # (same rationale as the clip/dedup decisions below).
                if (
                    analysis_region_prepared is not None
                    and not analysis_region_prepared.covers(sub_point)
                ):
                    continue
                if params.dedup_coincident:
                    coord_key = (round(sub_point.x, 3), round(sub_point.y, 3))
                    if coord_key in seen_coords:
                        continue
                    seen_coords.add(coord_key)
                # Open-space exclusion AFTER dedup — the legacy sequence
                # (dedup → open-space delete → pop threshold), so a junction
                # point consumed by dedup still shadows its duplicates even
                # when it is itself dropped here. Boundary-inclusive
                # ``intersects`` like legacy ``ST_Intersects``.
                if open_space_tree is not None and self._intersects_any(
                    sub_point, open_space_tree, open_space_polygons
                ):
                    continue
                n1_distance = abs(dist_along - llp_u)
                n2_distance = abs(dist_along - llp_v)
                # Containment: point-in-polygon via the STRtree.
                # First matching cell wins (sample points should
                # fall in exactly one cell; on a shared boundary
                # the lowest-index match is deterministic across
                # re-applies given fixed input ordering).
                container = self._find_container_via_tree(
                    sub_point, cell_tree, cell_polygons
                )
                # Legacy GHSCI v0 parity: when region.buffer_m is set,
                # the network is built from the buffered region and
                # extends outside the urban
                # polygon; without clipping, sample points along
                # those buffer edges get density observations that
                # corrupt within-city z-scores. clip_to_grid_cells
                # drops sample points outside the grid_cell set
                # (which RasterGridLoader clips to the urban polygon).
                if params.clip_to_grid_cells and container is None:
                    continue
                source_record_ref = (
                    f"{params.source_record_ref_prefix}_{current_index:08d}"
                )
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
                        # ``sub_point`` is in the network's metric CRS (typ.
                        # EPSG:3857), NOT canonical 4326 — sample_point is the one
                        # curated layer stored in metric CRS (CLAUDE.md "sample_point
                        # CRS" gotcha). Do NOT reproject to 4326 here; map read paths
                        # transform FROM this CRS via ``_layer_crs.layer_geometry_crs``.
                        geometry_wkb_hex=wkb_hex(sub_point),
                        name=None,
                        source_record_ref=source_record_ref,
                        attributes_json={
                            "edge_u": str(u),
                            "edge_v": str(v),
                            "point_index": current_index,
                            # Two-node interpolation inputs (legacy parity). n1/n2
                            # are the edge-endpoint OSMnx node ids; the offsets are
                            # the along-edge metres from this point to each. Stored
                            # always (harmless metadata; the modern nearest_node
                            # snap ignores them).
                            "n1": str(u),
                            "n2": str(v),
                            "n1_distance": float(n1_distance),
                            "n2_distance": float(n2_distance),
                            # The containing cell's population, for the origin
                            # threshold (Filter phase). Absent when the point is
                            # outside the grid or its cell has no population.
                            **(
                                {self._CELL_POPULATION_ATTR: cell_pop[container]}
                                if container is not None and container in cell_pop
                                else {}
                            ),
                        },
                        valid_from=ctx.started_at,
                    )
                )
                if container is not None:
                    relationships.append(
                        RelationshipWrite(
                            parent_feature_id=container,
                            child_feature_id=feature_id,
                            relationship_kind="spatial_containment",
                            derived_from_ingestion_run_id=ctx.ingestion_run_id,
                            valid_from=ctx.started_at,
                        )
                    )

        return CuratedWriteBatch(features=features, relationships=relationships)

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
        - filters run analysis-clip -> dedup -> open-space -> containment ->
          grid-clip, with dedup before open-space so a consumed junction
          point still shadows its duplicates.
        """
        import numpy as np
        import pandas as pd
        import shapely as sh
        from shapely.strtree import STRtree

        from ghsci.loaders.builtins._network_result import load_network_tables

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

        u_all = edges_gdf["u"].to_numpy()
        v_all = edges_gdf["v"].to_numpy()
        key_all = edges_gdf["key"].to_numpy()
        geoms = edges_gdf.geometry.to_numpy()

        # Straight-line synthesis for edges without stored geometry (legacy
        # ``_edge_geometry``); an edge whose endpoint coordinates are missing
        # is skipped, exactly like the legacy ``None`` return.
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

        interval = float(params.interval_m)
        counts = np.floor(lengths / interval).astype(np.int64) + 1
        total = int(counts.sum())
        edge_of_point = np.repeat(np.arange(len(geoms)), counts)
        starts = np.concatenate(([0], np.cumsum(counts)[:-1]))
        within = np.arange(total) - np.repeat(starts, counts)
        dists = within * interval
        pts = sh.line_interpolate_point(geoms[edge_of_point], dists)

        # Endpoint arc-length measures per edge (legacy ``_endpoint_measures``:
        # missing node coordinates fall back to (0, length), geometry assumed
        # u->v in that rare defensive case).
        u_xy = nodes_xy.reindex(u_e)
        v_xy = nodes_xy.reindex(v_e)
        have_uv = (u_xy.notna().all(axis=1) & v_xy.notna().all(axis=1)).to_numpy()
        # Points built only for the endpoints actually used, from x/y; the
        # canonical node table carries no geometry column by design.
        u_pts = np.full(len(u_e), None, dtype=object)
        v_pts = np.full(len(v_e), None, dtype=object)
        if have_uv.any():
            u_pts[have_uv] = sh.points(u_xy.to_numpy()[have_uv])
            v_pts[have_uv] = sh.points(v_xy.to_numpy()[have_uv])
        llp_u = np.zeros(len(geoms))
        llp_v = lengths.copy()
        if have_uv.any():
            llp_u[have_uv] = sh.line_locate_point(geoms[have_uv], u_pts[have_uv])
            llp_v[have_uv] = sh.line_locate_point(geoms[have_uv], v_pts[have_uv])
        n1_dist = np.abs(dists - llp_u[edge_of_point])
        n2_dist = np.abs(dists - llp_v[edge_of_point])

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

        # 3. Open-space exclusion (boundary-inclusive ``intersects``).
        if params.exclude_open_space:
            open_space_result = upstreams.get("open_space")
            if open_space_result is None:
                raise ValueError(
                    "SamplePointLoader: exclude_open_space=True requires the "
                    "'open_space' upstream loader in the apply chain."
                )
            os_polys = [
                _reproject_to(polygon, src_crs="EPSG:4326", dst_crs=network_crs)
                for polygon in self._load_open_space_polygons(open_space_result)
            ]
            if os_polys:
                os_tree = STRtree(os_polys)
                surv = np.flatnonzero(keep)
                hit_pt, _hit_poly = os_tree.query(pts[surv], predicate="intersects")
                keep[surv[np.unique(hit_pt)]] = False

        # 4. Containment: cells reprojected in ONE coordinate pass, bulk
        # STRtree query + elementwise ``covers`` verify, lowest cell index
        # wins (the ``_find_container_via_tree`` tie-break).
        import pyproj

        cell_ids = [cell_id for cell_id, _ref, _poly in grid_cells]
        cell_geoms_src = np.array(
            [poly for _id, _ref, poly in grid_cells], dtype=object
        )
        if params.grid_crs != network_crs:
            tf = pyproj.Transformer.from_crs(
                params.grid_crs, network_crs, always_xy=True
            )
            coords = sh.get_coordinates(cell_geoms_src)
            new_coords = np.column_stack(tf.transform(coords[:, 0], coords[:, 1]))
            cell_geoms = sh.set_coordinates(cell_geoms_src.copy(), new_coords)
        else:
            cell_geoms = cell_geoms_src
        cell_tree = STRtree(cell_geoms)
        surv = np.flatnonzero(keep)
        container = np.full(total, -1, dtype=np.int64)
        if surv.size:
            pt_i, cell_i = cell_tree.query(pts[surv], predicate="intersects")
            if len(pt_i):
                pair_order = np.lexsort((cell_i, pt_i))
                pt_s, cell_s = pt_i[pair_order], cell_i[pair_order]
                ok = sh.covers(cell_geoms[cell_s], pts[surv][pt_s])
                pt_ok, cell_ok = pt_s[ok], cell_s[ok]
                if len(pt_ok):
                    first = np.ones(len(pt_ok), dtype=bool)
                    first[1:] = pt_ok[1:] != pt_ok[:-1]
                    container[surv[pt_ok[first]]] = cell_ok[first]

        # 5. Grid clip: drop points no cell covers (needs ``container``).
        if params.clip_to_grid_cells:
            keep &= container >= 0

        # Emit (stage-1: same pydantic writes as the legacy walk; columnar
        # Arrow is plan phase P5).
        from ghsci.loaders.columnar import (
            ColumnarCuratedBatch,
            ColumnarFeatures,
            ColumnarRelationships,
        )

        kept = np.flatnonzero(keep)
        wkbs = sh.to_wkb(pts[kept], hex=True)
        col_ids: list[Any] = []
        col_wkb: list[str] = []
        col_ref: list[str] = []
        col_attrs: list[dict[str, Any]] = []
        rel_parent: list[Any] = []
        rel_child: list[int] = []
        for j, k in enumerate(kept):
            e = edge_of_point[k]
            source_record_ref = (
                f"{params.source_record_ref_prefix}_{point_index[k]:08d}"
            )
            cidx = int(container[k])
            wkb = wkbs[j]
            attrs: dict[str, Any] = {
                "edge_u": str(u_e[e]),
                "edge_v": str(v_e[e]),
                "point_index": int(point_index[k]),
                "n1": str(u_e[e]),
                "n2": str(v_e[e]),
                "n1_distance": float(n1_dist[k]),
                "n2_distance": float(n2_dist[k]),
            }
            if cidx >= 0 and cell_ids[cidx] in cell_pop:
                attrs[self._CELL_POPULATION_ATTR] = cell_pop[cell_ids[cidx]]
            col_ids.append(
                feature_id_for(feature_type_id, ctx.source_id, source_record_ref)
            )
            # Metric network CRS, NOT 4326 — the sample_point CRS contract
            # (see the legacy walk's comment).
            col_wkb.append(wkb.decode() if isinstance(wkb, bytes) else wkb)
            col_ref.append(source_record_ref)
            col_attrs.append(attrs)
            if cidx >= 0:
                rel_parent.append(cell_ids[cidx])
                rel_child.append(j)
        features_col = ColumnarFeatures(
            ids=col_ids,
            geometry_wkb_hex=col_wkb,
            source_record_ref=col_ref,
            attributes_json=col_attrs,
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
        return ColumnarCuratedBatch(
            features=features_col, relationships=relationships_col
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

    def _load_network_graph(self, network_result: LoaderRunResult) -> Any:
        """Load canonical tables (method name retained as a test seam).

        Older tests monkeypatch this private method with a synthetic NetworkX
        graph. Production returns ``NetworkTables`` and never constructs one.
        """
        from ghsci.loaders.builtins._network_result import load_network_tables

        return load_network_tables(network_result)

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

    def _load_cell_population(self, grid_result: LoaderRunResult) -> dict[Any, float]:
        """``{grid_cell_id: population_total}`` from the upstream cells (stamped on
        ``attributes_json`` by RasterGridLoader). Cells without the value are
        omitted — an origin in such a cell carries no ``cell_population``, so an
        enabled origin threshold drops it (``origin_pop_threshold.on_missing="drop"``).

        Keyed on the fixed ``population_total`` v1 curated-population contract
        (CLAUDE.md): a project that overrode RasterGridLoader's ``attribute_key``
        would also break ``population_per_sqkm`` + the density indicators, so this
        is a no-op assumption in practice, not a hidden coupling."""
        out: dict[Any, float] = {}
        for feat in grid_result.applied.get("features", []):
            if feat.type_slug != "grid_cell":
                continue
            pop = feat.attributes_json.get("population_total")
            if pop is not None:
                out[feat.id] = float(pop)
        return out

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

    @staticmethod
    def _intersects_any(
        point: shapely.geometry.Point,
        tree: Any,
        polygons: list[BaseGeometry],
    ) -> bool:
        """True when any indexed polygon intersects the point. STRtree's
        ``predicate="intersects"`` is symmetric (unlike ``covers`` — see
        ``_find_container_via_tree``), so candidates ARE matches; the explicit
        re-check is a cheap guard against bbox-only candidates on older
        shapely."""
        candidates = tree.query(point, predicate="intersects")
        return any(polygons[int(i)].intersects(point) for i in candidates)

    def _load_region_polygon(
        self, region_result: LoaderRunResult, record_ref: str
    ) -> BaseGeometry | None:
        """Polygon (canonical EPSG:4326) of the upstream region feature whose
        ``source_record_ref == record_ref`` (e.g. ``project_region``), or ``None``
        when absent. Used to clip origins to the unbuffered analysis region."""
        for feat in region_result.applied.get("features", []):
            if feat.type_slug == "region" and feat.source_record_ref == record_ref:
                return decode_wkb_hex(feat.geometry_wkb_hex)
        return None

    def _analysis_region_prepared(
        self,
        upstreams: dict[str, Any],
        record_ref: str | None,
        network_crs: str,
    ) -> Any | None:
        """Prepared analysis-region polygon (in ``network_crs``) for fast
        ``covers()`` origin clipping, or ``None`` when no clip is configured /
        the region feature is absent. The region polygon is canonical EPSG:4326;
        reproject into the network's metric CRS where sample points live."""
        if record_ref is None:
            return None
        region_polygon_4326 = self._load_region_polygon(upstreams["region"], record_ref)
        if region_polygon_4326 is None:
            return None
        from shapely.prepared import prep

        return prep(
            _reproject_to(region_polygon_4326, src_crs="EPSG:4326", dst_crs=network_crs)
        )

    def _edge_geometry(
        self, graph: Any, u: Any, v: Any, edge_data: dict[str, Any]
    ) -> BaseGeometry | None:
        """Return the shapely LineString for an edge. OSMnx writes
        the geometry into edge_data["geometry"] when the edge has
        intermediate vertices; otherwise we synthesize a straight
        line from the endpoint node coordinates."""
        if "geometry" in edge_data and edge_data["geometry"] is not None:
            return cast(BaseGeometry, edge_data["geometry"])
        try:
            u_data = graph.nodes[u]
            v_data = graph.nodes[v]
            return shapely.geometry.LineString(
                [(u_data["x"], u_data["y"]), (v_data["x"], v_data["y"])]
            )
        except (KeyError, TypeError):
            return None

    def _endpoint_measures(
        self, graph: Any, u: Any, v: Any, edge_geom: BaseGeometry
    ) -> tuple[float, float]:
        """``(llp_u, llp_v)`` — the along-edge arc length of each endpoint node,
        via ``edge_geom.project(node_point)``. Returns ``(0, length)`` if the
        node coordinates are unavailable (defensive; M8 NetworkLoader always
        writes x/y), assuming the geometry runs u→v in that fallback."""
        try:
            u_pt = shapely.geometry.Point(graph.nodes[u]["x"], graph.nodes[u]["y"])
            v_pt = shapely.geometry.Point(graph.nodes[v]["x"], graph.nodes[v]["y"])
        except (KeyError, TypeError):
            return 0.0, float(edge_geom.length)
        return float(edge_geom.project(u_pt)), float(edge_geom.project(v_pt))

    def _table_edge_geometry(
        self,
        node_xy: dict[Any, tuple[float, float]] | None,
        u: Any,
        v: Any,
        geometry: Any,
    ) -> BaseGeometry | None:
        """Resolve one table edge's geometry without a graph object."""
        if geometry is not None:
            return cast(BaseGeometry, geometry)
        if node_xy is None:
            return None
        try:
            return shapely.geometry.LineString([node_xy[u], node_xy[v]])
        except KeyError:
            return None

    def _table_endpoint_measures(
        self,
        node_xy: dict[Any, tuple[float, float]] | None,
        u: Any,
        v: Any,
        edge_geom: BaseGeometry,
    ) -> tuple[float, float]:
        """Project table node coordinates onto an edge polyline."""
        if node_xy is None:
            return 0.0, float(edge_geom.length)
        try:
            u_pt = shapely.geometry.Point(node_xy[u])
            v_pt = shapely.geometry.Point(node_xy[v])
        except KeyError:
            return 0.0, float(edge_geom.length)
        return float(edge_geom.project(u_pt)), float(edge_geom.project(v_pt))

    def _walk_edge(
        self, edge_geom: BaseGeometry, interval_m: float
    ) -> Iterable[tuple[shapely.geometry.Point, float]]:
        """Yield ``(Point, distance_along_edge)`` evenly spaced along the
        LineString. The first point sits at distance 0 (edge start), then at
        ``interval_m, 2*interval_m, …`` until the end of the edge.
        The end-of-edge point is included only when it lands
        exactly on a multiple — otherwise we'd double-count when
        two edges share an endpoint.

        The distance-along-edge is the legacy ``ST_LineLocatePoint`` measure the
        two-node interpolation needs (``n1_distance``/``n2_distance`` are derived
        from it against the projected endpoint positions in ``derive``)."""
        length = edge_geom.length
        if length == 0:
            return
        d = 0.0
        while d <= length:
            yield edge_geom.interpolate(d), d
            d += interval_m

    def _build_cell_tree(
        self,
        cell_polygons: list[tuple[Any, BaseGeometry]],
    ) -> Any:
        """Build a shapely STRtree over the reprojected cell polygons
        for fast O(log n) containment queries during the per-sample-
        point loop. Returns the tree; caller passes it alongside the
        original ``cell_polygons`` list (the tree's index order matches
        the list's insertion order, so we recover ``cell_id`` by
        index)."""
        from shapely.strtree import STRtree

        return STRtree([polygon for _, polygon in cell_polygons])

    def _find_container_via_tree(
        self,
        point: shapely.geometry.Point,
        cell_tree: Any,
        cell_polygons: list[tuple[Any, BaseGeometry]],
    ) -> Any | None:
        """STRtree-backed containment query. Returns the cell_id of
        the lowest-index polygon that ``covers`` the point, or
        ``None`` when no cell covers it.

        Implementation note on shapely's STRtree predicate
        semantics: ``tree.query(geom, predicate=p)`` evaluates
        ``geom.p(tree_geom)``, NOT ``tree_geom.p(geom)``. So
        ``predicate='covers'`` asks "does the point cover the
        polygon?" (always False) — wrong direction for our use.
        ``predicate='intersects'`` is symmetric and works as a fast
        bbox+strict-intersect filter; we then run the authoritative
        ``polygon.covers(point)`` test on the (typically very few)
        intersecting candidates to handle the boundary-inclusive
        case (``covers`` includes the boundary; ``contains`` would
        orphan sample points landing exactly on a cell edge/corner).

        When multiple cells cover the point (boundary case), picks
        the lowest tree-index match — deterministic "first cell wins"
        across re-applies given fixed input ordering.
        """
        candidates = cell_tree.query(point, predicate="intersects")
        if len(candidates) == 0:
            return None
        # Sort to make "lowest index wins" deterministic regardless
        # of STRtree's internal order.
        for idx in sorted(int(c) for c in candidates):
            cell_id, polygon = cell_polygons[idx]
            if polygon.covers(point):
                return cell_id
        return None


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
