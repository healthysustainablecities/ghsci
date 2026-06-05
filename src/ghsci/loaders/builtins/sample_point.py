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
GridLoader) reprojects on the fly via shapely + pyproj.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal
from uuid import NAMESPACE_DNS, UUID, uuid5

import shapely.geometry
import shapely.ops
import shapely.wkb
from pydantic import BaseModel, ConfigDict, field_validator
from shapely.geometry.base import BaseGeometry

from ghsci.loaders.decorator import source_loader
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
)
from ghsci.storage.ids import FeatureId, FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite

# ---------------------------------------------------------------------
# Loader params + expectations.
# ---------------------------------------------------------------------


class SamplePointLoaderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_type_id: str
    """Pre-registered ``feature_type.id`` for ``sample_point``
    (``geometry_family="point"``)."""

    region_record_ref: str = "project_region"

    origin_model: Literal["street_sample_points", "grid"] = "street_sample_points"
    """Where origin points come from (set by the resolver from
    ``street_network.origin_model``). ``street_sample_points`` (default)
    interpolates points every ``interval_m`` along the network;
    ``grid`` emits one origin at each grid-cell centroid (1:1 containment).
    Under ``grid`` the per-edge knobs (``interval_m``, ``clip_to_grid_cells``,
    ``source_record_ref_prefix``) do not apply."""

    interval_m: float = 30.0
    """Spacing between consecutive sample points along each network
    edge, in metres. Default 30 m matches GHSCI v0 + Higgs et al.
    2019 *Urban Liveability Index*. Lower for higher-resolution
    research designs (campus / kerb-level), but values <10 m start
    producing coincident interpolated points within OSMnx's edge-
    resolution noise floor."""

    grid_crs: str
    """Coordinate reference system the upstream GridLoader writes
    its grid_cell polygons in. **REQUIRED** — no default.

    Codex slice-10.1 round-3 review #1: a default is a silent
    assumption that can drift if a future GridLoader variant (or
    an operator's custom loader) ships polygons in a different
    CRS. Even if that default is correct for v1 GridLoader today,
    making it implicit hides the contract from the operator and
    makes drift undetectable.

    For v1 ``GridLoader`` (per ``loaders/builtins/grid.py``):
    operates in degree space → set ``grid_crs="EPSG:4326"``.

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

    Legacy GHSCI v0 parity: when ``ProjectConfig.region_buffer_m``
    is set (the legacy ``study_buffer`` step), the network is built
    from the buffered region (``project_region_buffered``) and so
    extends outside the urban polygon to capture peripheral edges
    that pedestrians might walk through. Sample points along those
    buffer edges fall OUTSIDE the urban polygon — and outside the
    grid_cell set, which is clipped to the urban polygon by
    RasterGridLoader.

    Without this clip, suburban sample points get density
    observations alongside urban ones. The within-city z-score
    standardisation in ``sp_walkability_index__legacy`` then mixes
    urban and suburban distributions, dragging the urban-area
    z-scores up by 100+ %.

    Set ``True`` to drop sample points without grid_cell coverage —
    matches legacy v0 behaviour where sample points stayed inside
    the urban polygon while the network extended into the buffer."""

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
    upstream_loaders=["region", "network", "raster_grid"],
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
    produces_feature_types=["sample_point"],
    produces_relationship_kinds=["spatial_containment"],
    parameters=SamplePointLoaderParams,
    expectation_set=SamplePointExpectations,
)
class SamplePointLoader:
    """Generates evenly-spaced sample points along the pedestrian
    network; writes containment relationships into grid_cells."""

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = SamplePointLoaderParams.model_validate(ctx.params)
        feature_type_id = FeatureTypeId(UUID(params.feature_type_id))

        grid_cells = list(self._load_grid_cells(upstreams["raster_grid"]))
        if not grid_cells:
            raise ValueError(
                "SamplePointLoader: upstream 'raster_grid' loader "
                "produced zero features; cannot emit containment "
                "relationships. Verify RasterGridLoader applied successfully."
            )

        # The ``grid`` origin model needs only the network's CRS (to place
        # cell-centroid origins in the network's metric space) — it never walks
        # edges — so read the CRS from the sentinel instead of deserialising
        # the GeoParquet and rebuilding the (expensive) routing graph.
        if params.origin_model == "grid":
            network_crs = self._network_target_crs(upstreams["network"])
            reprojected = self._reproject_cells(
                grid_cells, params.grid_crs, network_crs
            )
            return self._emit_grid_origins(ctx, feature_type_id, reprojected)

        # ``street_sample_points`` walks every edge, so it needs the full graph.
        # Codex slice-10.1 review #1 (HIGH) + round-2 #1 (HIGH): the network is
        # in its target_crs (metric, typ. EPSG:3857); the grid is in
        # ``params.grid_crs`` (typ. EPSG:4326). Reproject the grid cells INTO
        # the network CRS so containment runs in a single coordinate space
        # (a no-op when the CRSes match — pyproj short-circuits identity).
        graph = self._load_network_graph(upstreams["network"])
        network_crs = self._network_crs(graph)
        reprojected = self._reproject_cells(grid_cells, params.grid_crs, network_crs)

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

        point_index = 0
        for u, v, _key, edge_data in graph.edges(keys=True, data=True):
            edge_geom = self._edge_geometry(graph, u, v, edge_data)
            if edge_geom is None or edge_geom.length == 0:
                continue
            for sub_point in self._walk_edge(edge_geom, params.interval_m):
                # Assign the id from the absolute walk-position and advance
                # the counter for EVERY sub-point, before the clip decision
                # below. If the counter only advanced for kept points, toggling
                # clip_to_grid_cells would shift every following point's
                # source_record_ref (and thus its deterministic feature_id),
                # breaking scenario replay across a flag change.
                current_index = point_index
                point_index += 1
                # Containment: point-in-polygon via the STRtree.
                # First matching cell wins (sample points should
                # fall in exactly one cell; on a shared boundary
                # the lowest-index match is deterministic across
                # re-applies given fixed input ordering).
                container = self._find_container_via_tree(
                    sub_point, cell_tree, cell_polygons
                )
                # Legacy GHSCI v0 parity: when region_buffer_m is set,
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
                feature_id = FeatureId(
                    uuid5(
                        NAMESPACE_DNS,
                        f"ghsci.feature|{feature_type_id}|"
                        f"{ctx.source_id}|{source_record_ref}",
                    )
                )
                features.append(
                    FeatureWrite(
                        id=feature_id,
                        feature_type_id=feature_type_id,
                        type_slug="sample_point",
                        source_id=ctx.source_id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=shapely.wkb.dumps(sub_point).hex().upper(),
                        name=None,
                        source_record_ref=source_record_ref,
                        attributes_json={
                            "edge_u": str(u),
                            "edge_v": str(v),
                            "point_index": current_index,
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

    def _emit_grid_origins(
        self,
        ctx: LoaderContext,
        feature_type_id: FeatureTypeId,
        reprojected_cells: list[tuple[Any, str, BaseGeometry]],
    ) -> CuratedWriteBatch:
        """``origin_model="grid"``: emit one origin per grid cell at its
        centroid (in the network's metric CRS, like every other sample
        point), with a 1:1 ``spatial_containment`` edge back to its cell.

        The sample point's identity is keyed off the cell's stable
        ``source_record_ref`` so re-applies are deterministic and a
        cell maps to the same origin id across runs. The centroid is
        taken in network CRS (the polygons are already reprojected), so
        AccessibilityLoader snaps it to the graph exactly as it does an
        edge-walk point — no downstream code distinguishes the two
        origin models."""
        features: list[FeatureWrite] = []
        relationships: list[RelationshipWrite] = []
        for cell_id, cell_ref, polygon in reprojected_cells:
            if polygon.is_empty:
                continue
            centroid = polygon.centroid
            source_record_ref = f"gc_{cell_ref}"
            feature_id = FeatureId(
                uuid5(
                    NAMESPACE_DNS,
                    f"ghsci.feature|{feature_type_id}|"
                    f"{ctx.source_id}|{source_record_ref}",
                )
            )
            features.append(
                FeatureWrite(
                    id=feature_id,
                    feature_type_id=feature_type_id,
                    type_slug="sample_point",
                    source_id=ctx.source_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    geometry_wkb_hex=shapely.wkb.dumps(centroid).hex().upper(),
                    name=None,
                    source_record_ref=source_record_ref,
                    attributes_json={
                        "origin_model": "grid",
                        "grid_cell_ref": cell_ref,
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
        """Rebuild the osmnx graph from the network sentinel's GeoArrow
        GeoParquet nodes+edges (shared with AccessibilityLoader)."""
        from ghsci.loaders.builtins._network_io import load_network_graph

        return load_network_graph(network_result)

    def _network_target_crs(self, network_result: LoaderRunResult) -> str:
        """Read the network's metric CRS from the sentinel without rebuilding
        the graph (used by the ``grid`` origin model, which needs only the CRS)."""
        from ghsci.loaders.builtins._network_io import read_network_target_crs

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
            polygon = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
            yield feat.id, feat.source_record_ref, polygon

    def _edge_geometry(
        self, graph: Any, u: Any, v: Any, edge_data: dict[str, Any]
    ) -> BaseGeometry | None:
        """Return the shapely LineString for an edge. OSMnx writes
        the geometry into edge_data["geometry"] when the edge has
        intermediate vertices; otherwise we synthesize a straight
        line from the endpoint node coordinates."""
        if "geometry" in edge_data and edge_data["geometry"] is not None:
            return edge_data["geometry"]
        try:
            u_data = graph.nodes[u]
            v_data = graph.nodes[v]
            return shapely.geometry.LineString(
                [(u_data["x"], u_data["y"]), (v_data["x"], v_data["y"])]
            )
        except (KeyError, TypeError):
            return None

    def _walk_edge(
        self, edge_geom: BaseGeometry, interval_m: float
    ) -> Iterable[shapely.geometry.Point]:
        """Yield Points evenly spaced along the LineString. The
        first point sits at distance 0 (edge start), then at
        ``interval_m, 2*interval_m, …`` until the end of the edge.
        The end-of-edge point is included only when it lands
        exactly on a multiple — otherwise we'd double-count when
        two edges share an endpoint."""
        length = edge_geom.length
        if length == 0:
            return
        d = 0.0
        while d <= length:
            yield edge_geom.interpolate(d)
            d += interval_m

    def _network_crs(self, graph: Any) -> str:
        """Read the CRS the network graph was projected to. OSMnx
        stamps it on ``graph.graph['crs']`` (NetworkLoader sets this
        explicitly via ``ox.project_graph(to_crs=...)``). Default to
        the v1 architectural choice (EPSG:3857) if the attr is
        somehow missing — better than raising on something operators
        could legitimately omit, but the M8 NetworkLoader always
        sets it."""
        crs = graph.graph.get("crs") if hasattr(graph, "graph") else None
        if crs is None:
            return "EPSG:3857"
        if isinstance(crs, str):
            return crs
        # pyproj.CRS or osmnx-style dict — coerce via str()
        return str(crs)

    def _find_container(
        self,
        point: shapely.geometry.Point,
        cell_polygons: list[tuple[Any, BaseGeometry]],
    ) -> Any | None:
        """Linear scan over grid cells; return the FIRST cell whose
        polygon covers the point. Uses ``covers`` (interior + boundary)
        rather than ``contains`` (interior only) so that a sample
        point landing exactly on a cell boundary still gets a parent
        — which matters at the 30m sample-spacing scale where edge
        starts at network nodes that happen to fall on grid boundaries
        produce many such points. The "first cell wins" rule keeps
        re-applies deterministic for points on shared boundaries.

        O(n) scan kept for unit-test convenience; the production
        path (``derive``) uses the STRtree-backed ``_find_container_via_tree``.
        """
        for cell_id, polygon in cell_polygons:
            if polygon.covers(point):
                return cell_id
        return None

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
        case (matches the linear-scan ``_find_container`` semantics).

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
    """Reproject a shapely geometry from src_crs to dst_crs via
    pyproj. No-op when the two CRSes are the same string. Cheap to
    call — pyproj caches the Transformer; small-region tests with
    a single transform per grid cell pay zero perf overhead in
    practice."""
    if src_crs == dst_crs:
        return geom
    from pyproj import Transformer

    transformer = Transformer.from_crs(src_crs, dst_crs, always_xy=True)
    return shapely.ops.transform(transformer.transform, geom)


__all__ = [
    "SamplePointExpectations",
    "SamplePointLoader",
    "SamplePointLoaderParams",
]
