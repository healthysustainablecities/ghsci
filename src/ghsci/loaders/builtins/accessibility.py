"""``AccessibilityLoader`` — per-sample-point distance to nearest
destination, computed via pandana's batch shortest-path engine
(M10 slice 10.2).

Per ``docs/architecture/M10_PLAN.md`` slice 10.2: the heavyweight
of the M10 plan. Replaces ~600 LOC of legacy custom dijkstra +
join logic with a pandana-backed batch query.

**Workflow** (linear, no cascade):
1. Load the pickled OSMnx graph from the upstream ``network`` sentinel.
2. Build a ``pandana.Network`` from the graph's nodes + edges
   (one C-level construction; subsequent queries are vectorized).
3. Map each sample_point feature → nearest network node (pandana's
   ``get_node_ids``).
4. For each destination category (from ``DESTINATION_CATEGORIES``
   below), filter the upstream destination features (POIs / open
   spaces / pt_stops) by the category's criterion, register them
   on the pandana network via ``set_pois``, then call
   ``nearest_pois(distance=accessibility_distance, num_pois=1)``.
5. Each query returns one row per network node with the distance
   to its nearest registered POI; we propagate the value to the
   sample_point through the precomputed sample → node mapping.
6. Emit one ``ObservationWrite`` per (sample_point, category) with
   ``attribute_key = "distance_to_nearest_{category}_m"`` and
   ``value_numeric = distance_m``.

**Why pandana** (per the user-approved direction): the legacy v0
ran per-sample-point dijkstra in a Python loop. pandana does the
same shortest-path math but ~100× faster: one C-level batch call
per category, vectorized over the entire network. Industry standard
for this exact workload (Conveyal R5, OpenTripPlanner Analyst,
UDST's own urbanaccess).

**Output**: only observations (no new feature emissions). The 8
emitted observation keys feed directly into the Family-1 and
Family-2 indicator decorators in slice 10.4. Slice 10.3 (this
loader's part 2) adds two more density observations
(population_within_1000m, intersection_density_within_1000m).

**No null observations on out-of-reach destinations**: pandana
returns ``+inf`` when no POI is within ``max_distance``; we emit
the observation with ``value_numeric=None`` + ``quality_flag="missing"``
in that case so indicators can score 0 (legacy v0 used the same
convention; matches the soft-threshold formula's "score → 0 as
distance → ∞" asymptote).
"""

from __future__ import annotations

import math
import pickle
from collections.abc import Iterable
from pathlib import Path
from typing import Any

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
from ghsci.storage.interfaces.observation import ObservationWrite

# ---------------------------------------------------------------------
# Destination-category configuration.
#
# Each entry maps an integration_role + a feature predicate (run on
# attributes_json) to the canonical observation attribute_key the
# indicator catalog expects (see 11_INDICATOR_CATALOG.md).
# ---------------------------------------------------------------------


class _DestSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    attribute_key: str
    """``distance_to_nearest_<name>_m``."""

    upstream_role: str
    """integration_role of the producing loader (poi / open_space / gtfs)."""

    type_slug: str
    """``feature_type.type_slug`` to filter on."""

    predicate_kind: str
    """How to filter the upstream features:
    - ``"category"``: features with ``attributes_json[category_id] == criterion``
    - ``"area_ha_ge"``: features with ``attributes_json[area_ha] >= float(criterion)``
    - ``"all"``: every feature of the given type_slug
    - ``"headway_le"``: features with ``attributes_json[headway_min]`` ≤ ``int(criterion)``
    """

    criterion: str
    """The argument to predicate_kind. ``""`` for ``"all"``."""


# Default destinations covering all 8 sample-point distance
# observations in 11_INDICATOR_CATALOG.md Families 1.1-1.8.
DESTINATION_CATEGORIES: list[_DestSpec] = [
    _DestSpec(
        attribute_key="distance_to_nearest_fresh_food_market_m",
        upstream_role="poi",
        type_slug="poi",
        predicate_kind="category",
        criterion="fresh_food_market",
    ),
    _DestSpec(
        attribute_key="distance_to_nearest_convenience_m",
        upstream_role="poi",
        type_slug="poi",
        predicate_kind="category",
        criterion="convenience",
    ),
    _DestSpec(
        attribute_key="distance_to_nearest_public_transport_osm_m",
        upstream_role="poi",
        type_slug="poi",
        predicate_kind="category",
        criterion="pt_any",
    ),
    _DestSpec(
        attribute_key="distance_to_nearest_public_open_space_any_m",
        upstream_role="open_space",
        type_slug="open_space",
        predicate_kind="all",
        criterion="",
    ),
    _DestSpec(
        attribute_key="distance_to_nearest_public_open_space_large_m",
        upstream_role="open_space",
        type_slug="open_space",
        predicate_kind="area_ha_ge",
        criterion="1.5",
    ),
    _DestSpec(
        attribute_key="distance_to_nearest_pt_stop_m",
        upstream_role="gtfs",
        type_slug="pt_stop",
        predicate_kind="all",
        criterion="",
    ),
    _DestSpec(
        attribute_key="distance_to_nearest_pt_stop_with_headway_le_30min_m",
        upstream_role="gtfs",
        type_slug="pt_stop",
        predicate_kind="headway_le",
        criterion="30",
    ),
    _DestSpec(
        attribute_key="distance_to_nearest_pt_stop_with_headway_le_20min_m",
        upstream_role="gtfs",
        type_slug="pt_stop",
        predicate_kind="headway_le",
        criterion="20",
    ),
]


# ---------------------------------------------------------------------
# Loader params + expectations.
# ---------------------------------------------------------------------


class AccessibilityLoaderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    accessibility_distance_m: float = 1500.0
    """Maximum search radius for nearest-POI queries, in metres.
    Default 1500 m (legacy GHSCI v0): enough headroom around the
    indicator-side 500 m soft-threshold to give meaningful score
    decay before clamping to 0. Higher values cost more compute
    per query (pandana fills increasingly larger neighborhoods);
    1500 m balances research validity vs compute on city-scale
    networks."""

    poi_crs: str
    """CRS of upstream PoiLoader features. v1 PoiLoader writes
    EPSG:4326; operators MUST set explicitly (no default).
    Codex slice-10.2 round-1 review #1: a single ``grid_crs``
    covering all 3 destination upstreams couldn't validate per-
    upstream consistency — a custom variant of one loader
    emitting a different CRS would silently corrupt distance math
    on its category. Splitting into per-upstream CRS params is
    the only way to catch divergent variants at param-validation
    time."""

    open_space_crs: str
    """CRS of upstream OpenSpaceLoader features. v1 emits
    EPSG:4326. Same explicit-no-default posture as ``poi_crs``."""

    gtfs_crs: str
    """CRS of upstream GtfsLoader features. v1 emits EPSG:4326
    (raw lat/lon from stops.txt). Same posture."""

    @field_validator("accessibility_distance_m")
    @classmethod
    def _positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError(f"accessibility_distance_m must be > 0; got {value!r}")
        return value


class AccessibilityExpectations(ExpectationSet):
    expected_min_observations: int = 1
    """At least one observation. Tests with empty destinations or
    sample points produce 0; production runs always emit thousands."""


# ---------------------------------------------------------------------
# Loader.
# ---------------------------------------------------------------------


@source_loader(
    provider="derived",
    integration_role="accessibility",
    upstream_loaders=[
        "region",
        "network",
        "sample_points",
        "poi",
        "open_space",
        "gtfs",
    ],
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
    parameters=AccessibilityLoaderParams,
    expectation_set=AccessibilityExpectations,
)
class AccessibilityLoader:
    """Computes per-sample-point distance to nearest destination
    across 8 categories via pandana's batch shortest-path engine."""

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        params = AccessibilityLoaderParams.model_validate(ctx.params)

        # Load the upstream network graph (M8 slice 4 sentinel
        # contract) and the sample points (M10 slice 10.1).
        graph = self._load_network_graph(upstreams["network"])
        sample_points = self._load_sample_points(upstreams["sample_points"])
        if not sample_points:
            return CuratedWriteBatch()

        # Build pandana.Network — one C-level construction; all
        # subsequent category queries are vectorized over it.
        pdna_net = self._build_pandana_network(graph)

        # Map each sample_point feature → nearest network node id.
        # pandana's get_node_ids takes (x, y) Series; we feed
        # sample-point centroid coordinates in the network's CRS.
        network_crs = self._network_crs(graph)
        sp_node_ids = self._map_sample_points_to_nodes(pdna_net, sample_points)

        # Group destinations by upstream_role so we filter from each
        # role's `applied['features']` once, then partition by
        # category criterion. Each upstream has its own CRS param
        # (codex slice-10.2 round-1 #1: per-upstream CRSes catch
        # divergence at param-validation time).
        upstream_crs_for_role = {
            "poi": params.poi_crs,
            "open_space": params.open_space_crs,
            "gtfs": params.gtfs_crs,
        }
        observations: list[ObservationWrite] = []
        for dest in DESTINATION_CATEGORIES:
            upstream_result = upstreams.get(dest.upstream_role)
            if upstream_result is None:
                # Loader chain may legitimately omit a role (e.g.
                # a project without GTFS); skip gracefully rather
                # than fail.
                continue
            src_crs = upstream_crs_for_role[dest.upstream_role]
            destinations = list(
                self._filter_destinations(upstream_result, dest, src_crs, network_crs)
            )
            if not destinations:
                # No destinations of this kind in the AOI → emit
                # null observations on every sample point so
                # indicator-side soft-threshold scoring lands at 0.
                for sp_id, _node_id in sp_node_ids:
                    observations.append(
                        self._null_observation(ctx, sp_id, dest.attribute_key)
                    )
                continue

            # Run pandana batch query for this category.
            distances = self._batch_nearest_distance(
                pdna_net=pdna_net,
                destinations=destinations,
                category_label=dest.attribute_key,
                max_distance_m=params.accessibility_distance_m,
            )
            # `distances` is a dict[node_id → distance_m]; map back
            # to sample_point_id and emit observations.
            for sp_id, node_id in sp_node_ids:
                d = distances.get(node_id)
                if d is None or math.isinf(d):
                    observations.append(
                        self._null_observation(ctx, sp_id, dest.attribute_key)
                    )
                else:
                    observations.append(
                        ObservationWrite(
                            feature_id=sp_id,
                            source_id=ctx.source_id,
                            ingestion_run_id=ctx.ingestion_run_id,
                            attribute_key=dest.attribute_key,
                            value_type="numeric",
                            value_numeric=float(d),
                            unit="m",
                            quality_flag="ok",
                            valid_from=ctx.started_at,
                            lineage_json={
                                "category": dest.criterion or dest.predicate_kind,
                                "max_distance_m": params.accessibility_distance_m,
                            },
                        )
                    )

        return CuratedWriteBatch(observations=observations)

    def _load_network_graph(self, network_result: LoaderRunResult) -> Any:
        feats = network_result.applied.get("features", [])
        sentinel = next((f for f in feats if f.type_slug == "network"), None)
        if sentinel is None:
            raise ValueError(
                "AccessibilityLoader: upstream 'network' loader produced "
                "no sentinel feature; cannot compute distances."
            )
        artifact_path = Path(sentinel.attributes_json["artifact_path"])
        if not artifact_path.is_file():
            raise FileNotFoundError(
                f"AccessibilityLoader: network artifact {artifact_path!s} "
                "missing on disk."
            )
        with artifact_path.open("rb") as fp:
            return pickle.load(fp)  # noqa: S301

    def _load_sample_points(
        self, sp_result: LoaderRunResult
    ) -> list[tuple[Any, shapely.geometry.Point]]:
        """Load (sample_point_id, Point) pairs from the upstream
        SamplePointLoader. The points are in the network's metric
        CRS already (per slice 10.1's contract)."""
        feats = sp_result.applied.get("features", [])
        out: list[tuple[Any, shapely.geometry.Point]] = []
        for feat in feats:
            if feat.type_slug != "sample_point":
                continue
            geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
            out.append((feat.id, geom))
        return out

    def _network_crs(self, graph: Any) -> str:
        crs = graph.graph.get("crs") if hasattr(graph, "graph") else None
        if crs is None:
            return "EPSG:3857"
        return str(crs) if not isinstance(crs, str) else crs

    def _build_pandana_network(self, graph: Any) -> Any:
        """Convert the OSMnx-style MultiDiGraph into a
        ``pandana.Network``. pandana wants flat numpy/pandas arrays
        of node coordinates + edge endpoints + edge weights; the
        MultiDiGraph carries everything we need."""
        import pandana
        import pandas as pd

        node_data = []
        for nid, data in graph.nodes(data=True):
            node_data.append((nid, data["x"], data["y"]))
        nodes_df = pd.DataFrame(node_data, columns=["node_id", "x", "y"])
        nodes_df = nodes_df.set_index("node_id")

        edge_data = []
        for u, v, data in graph.edges(data=True):
            length = float(data.get("length", 0.0)) or self._edge_length(graph, u, v)
            edge_data.append((u, v, length))
        edges_df = pd.DataFrame(edge_data, columns=["from", "to", "weight"])

        return pandana.Network(
            nodes_df["x"],
            nodes_df["y"],
            edges_df["from"],
            edges_df["to"],
            edges_df[["weight"]],
            twoway=True,
        )

    def _edge_length(self, graph: Any, u: Any, v: Any) -> float:
        """Fallback length: straight-line distance between node
        coords in metric CRS. Used only when the OSMnx edge dict
        is missing the ``length`` attribute (shouldn't happen for
        M8 NetworkLoader output, but defensive)."""
        u_data = graph.nodes[u]
        v_data = graph.nodes[v]
        return math.hypot(u_data["x"] - v_data["x"], u_data["y"] - v_data["y"])

    def _map_sample_points_to_nodes(
        self,
        pdna_net: Any,
        sample_points: list[tuple[Any, shapely.geometry.Point]],
    ) -> list[tuple[Any, Any]]:
        """Use pandana's ``get_node_ids`` to find the nearest
        network node for each sample point. Returns a list of
        ``(sample_point_id, node_id)`` pairs preserving order."""
        import pandas as pd

        xs = pd.Series([pt.x for _, pt in sample_points])
        ys = pd.Series([pt.y for _, pt in sample_points])
        node_ids = pdna_net.get_node_ids(xs, ys)
        return [
            (sp_id, int(node_ids.iloc[i]))
            for i, (sp_id, _pt) in enumerate(sample_points)
        ]

    def _filter_destinations(
        self,
        upstream_result: LoaderRunResult,
        dest: _DestSpec,
        grid_crs: str,
        network_crs: str,
    ) -> Iterable[shapely.geometry.Point]:
        """Yield destination points (in network CRS) that match
        the category criterion. POIs/pt_stops are already points;
        open_space polygons collapse to ``ST_PointOnSurface`` for
        the network-distance computation (matches legacy v0's
        polygon-centroid handling)."""
        feats = upstream_result.applied.get("features", [])
        for feat in feats:
            if feat.type_slug != dest.type_slug:
                continue
            if not self._matches_predicate(feat, dest):
                continue
            geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
            if geom.geom_type != "Point":
                geom = geom.representative_point()
            # Reproject from grid_crs (the upstream loader's CRS)
            # into the network CRS so coordinates align.
            point = _reproject_point(geom, src_crs=grid_crs, dst_crs=network_crs)
            yield point

    def _matches_predicate(self, feat: Any, dest: _DestSpec) -> bool:
        """Apply the destination spec's predicate against the
        feature's ``attributes_json``."""
        attrs = getattr(feat, "attributes_json", {}) or {}
        if dest.predicate_kind == "all":
            return True
        if dest.predicate_kind == "category":
            return attrs.get("category_id") == dest.criterion
        if dest.predicate_kind == "area_ha_ge":
            try:
                area = float(attrs.get("area_ha", 0))
                return area >= float(dest.criterion)
            except (TypeError, ValueError):
                return False
        if dest.predicate_kind == "headway_le":
            hw = attrs.get("headway_min")
            if hw is None:
                return False
            try:
                return float(hw) <= float(dest.criterion)
            except (TypeError, ValueError):
                return False
        raise ValueError(
            f"AccessibilityLoader: unknown predicate_kind {dest.predicate_kind!r}"
        )

    def _batch_nearest_distance(
        self,
        *,
        pdna_net: Any,
        destinations: list[shapely.geometry.Point],
        category_label: str,
        max_distance_m: float,
    ) -> dict[int, float]:
        """One pandana batch call per category. Returns
        ``{node_id: distance_m}`` for every node in the network
        that has a registered POI within ``max_distance_m``."""
        import pandas as pd

        # Register POIs onto pandana network.
        xs = pd.Series([p.x for p in destinations])
        ys = pd.Series([p.y for p in destinations])
        pdna_net.set_pois(
            category=category_label,
            maxdist=max_distance_m,
            maxitems=1,
            x_col=xs,
            y_col=ys,
        )

        # Batch nearest-POI query.
        result = pdna_net.nearest_pois(
            distance=max_distance_m,
            category=category_label,
            num_pois=1,
        )
        # `result` is a DataFrame indexed by node_id with columns
        # being the rank (1-num_pois). Take the rank-1 column.
        col = result.columns[0]
        return {int(idx): float(d) for idx, d in result[col].items()}

    def _null_observation(
        self, ctx: LoaderContext, sp_id: Any, attribute_key: str
    ) -> ObservationWrite:
        """Emit a null distance observation when no destination of
        this category is reachable. Uses ``quality_flag="null"``
        (the canonical M5 enum value for "no value, by design") —
        indicator-side soft-threshold scoring naturally lands at 0
        for null distance per the catalog's score formula
        asymptote."""
        return ObservationWrite(
            feature_id=sp_id,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            attribute_key=attribute_key,
            value_type="numeric",
            value_numeric=None,
            unit="m",
            quality_flag="null",
            valid_from=ctx.started_at,
            lineage_json={"reason": "no_destination_within_max_distance"},
        )


# ---------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------


def _reproject_point(
    geom: BaseGeometry, *, src_crs: str, dst_crs: str
) -> shapely.geometry.Point:
    """Reproject a shapely Point from src_crs to dst_crs via
    pyproj.Transformer (cached). No-op when CRSes match. Same
    helper pattern as SamplePointLoader._reproject_to but
    specialized for points (avoids the LineString/Polygon path)."""
    if src_crs == dst_crs:
        return geom  # type: ignore[return-value]
    from pyproj import Transformer

    transformer = Transformer.from_crs(src_crs, dst_crs, always_xy=True)
    x, y = transformer.transform(geom.x, geom.y)
    return shapely.geometry.Point(x, y)


__all__ = [
    "DESTINATION_CATEGORIES",
    "AccessibilityExpectations",
    "AccessibilityLoader",
    "AccessibilityLoaderParams",
]
