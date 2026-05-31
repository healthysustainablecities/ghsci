"""``AccessibilityLoader`` — per-sample-point distance to nearest
destination, computed via rustworkx multi-source Dijkstra
(M10 slice 10.2).

Per ``docs/architecture/M10_PLAN.md`` slice 10.2: the heavyweight
of the M10 plan. Replaces ~600 LOC of legacy custom per-sample
dijkstra in a Python loop with a thin wrapper over rustworkx's
batch shortest-path engine.

**Engine choice (rustworkx)**: an earlier slice-10.2 draft used
pandana, but pandana's parent org (UDST) has been in maintenance
mode since 2021 — same status as the urbanaccess dep we already
deleted in M9. ``rustworkx`` is the current industry-standard
Python graph library: IBM Quantum group, Rust-backed, actively
maintained, already in our M7 deps. Same algorithmic complexity
as pandana (O((V+E) log V) per category) implemented via the
standard "virtual super-source" pattern.

**Workflow** (linear, no cascade):
1. Load the pickled OSMnx graph from the upstream ``network`` sentinel.
2. Build a ``rustworkx.PyGraph`` once from the graph's nodes +
   edges; build a ``scipy.spatial.KDTree`` over node coordinates
   for fast nearest-node lookups. Reused across all 8 categories.
3. Map each sample_point feature → nearest network node via the
   KDTree.
4. For each destination category (from ``DESTINATION_CATEGORIES``
   below), filter the upstream destination features (POIs / open
   spaces / pt_stops) by the category's criterion, snap each
   destination to its nearest network node, then run multi-source
   Dijkstra: add a virtual super-source connected to every POI
   node with zero-weight edges, run single-source Dijkstra from
   the super-source with a ``max_distance`` cutoff, drop the
   super-source from the result.
5. Each query returns ``{node_idx: distance_to_nearest_POI_m}``;
   we propagate to the sample_point through the precomputed
   sample → node mapping.
6. Emit one ``ObservationWrite`` per (sample_point, category) with
   ``attribute_key = "distance_to_nearest_{category}_m"`` and
   ``value_numeric = distance_m``.

**Output**: only observations (no new feature emissions). The 8
emitted observation keys feed directly into the Family-1 and
Family-2 indicator decorators in slice 10.4. Slice 10.3 (this
loader's part 2) adds two more density observations
(population_within_1000m, intersection_density_within_1000m).

**Null observations on out-of-reach destinations**: rustworkx
omits unreachable nodes from its result; we emit the observation
with ``value_numeric=None`` + ``quality_flag="null"`` in that
case so indicators score 0 (matches the soft-threshold formula's
"score → 0 as distance → ∞" asymptote).
"""

from __future__ import annotations

import math
import pickle
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

import shapely.geometry
import shapely.ops
import shapely.wkb
from pydantic import BaseModel, ConfigDict, field_validator, model_validator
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

    grid_cells_crs: str | None = None
    """CRS of upstream GridLoader features. Required when slice-10.3
    density emission is active (``target_year`` is set). Defaults to
    ``None`` — when both ``target_year`` and ``grid_cells_crs`` are
    None, density observations are skipped entirely. **Setting
    ``target_year`` without this raises ``ValueError`` at param
    construction** (see ``_density_config_complete``); the silent-
    skip path is only reachable by setting BOTH to None. Same
    explicit-no-default posture as the destination CRS params once
    activated."""

    density_buffer_m: float = 1000.0
    """Network-buffer radius for the population + intersection
    density observations (slice 10.3, Family 2 indicator inputs).
    Default 1000 m matches GHSCI v0 + Higgs et al. 2019 *Urban
    Liveability Index*. The accessibility radius
    (``accessibility_distance_m``) is INDEPENDENT of this — they
    measure different things (nearest-destination vs neighbourhood
    population)."""

    target_year: int | None = None
    """The year of RasterGridLoader's population observations to read,
    used to construct the attribute key
    ``population_total_<target_year>`` when ``pop_attribute_key`` is
    not explicitly set. ``None`` skips density emission entirely
    (Family 2 indicators won't have observations to read; useful for
    projects that don't want population-aware indicators). When set,
    must match the year RasterGridLoader was configured with at the
    project level."""

    pop_attribute_key: str | None = None
    """Optional override for the observation attribute_key the density
    path reads from grid_cells. ``None`` (default) uses the v2
    convention ``f"population_total_{target_year}"``. The resolver
    passes ``raster_grid_params["attribute_key"]`` (the value
    RasterGridLoader was actually configured with — not a hardcoded
    string), so density stays consistent with whatever the chain
    wrote. Without the override, density would scan a key the loader
    chain never wrote, emitting zero density observations and
    silently breaking Family 2/3 composites."""

    intersection_count_tolerance_m: float | None = None
    """How to count "intersections" per network node.

    ``None`` (default, v2 modern): an intersection is any graph node
    with degree ≥ 3 in the post-projection, post-simplify graph.
    ``int_flag_per_node[n] = 1`` iff ``rx_graph.degree(n) >= 3``.

    ``<positive float>`` (legacy GHSCI v0): an intersection is a
    cluster returned by ``osmnx.consolidate_intersections(graph,
    tolerance=intersection_count_tolerance_m, rebuild_graph=False,
    dead_ends=False)``. Each cluster is snapped to its nearest
    network node, and that node carries ``int_flag = 1`` (every
    other node gets 0). Reproduces legacy ``_03_create_network_resources.py``::

        intersections = ox.consolidate_intersections(
            G_proj, tolerance=12, rebuild_graph=False, dead_ends=False)

    Legacy's documented default is 12 m. On Las Palmas:
    ``pyrosm + simplify + consolidate(tol=12, rebuild=False)`` gives
    8,626 clusters vs legacy's 5,405 — a 60% pyrosm-vs-osmium reader
    drift that the v2 NetworkLoader can't close without swapping
    readers (see ``network.py:99-115``). On that PBF, tolerance=20
    yields ~5,769 clusters (within 7% of legacy). Calibrate
    per-city if exact parity matters; the algorithm is faithful to
    legacy at any tolerance value.
    """

    density_formula: Literal["network_buffer_sum", "unique_cell_mean"] = (
        "network_buffer_sum"
    )
    """How to compute Family-2 density observations.

    ``"network_buffer_sum"`` (v2 default; modern): per sample point,
    ``Σ(reachable_node_attribute) / (π · buffer_km²)`` where reachable
    is the set of nodes within ``density_buffer_m`` network distance.
    Population is split equally over a cell's network nodes; the sum
    over reachable nodes is normalised by the geometric disc area
    (π · buffer_km²). Result is "people per km² over the network-
    reachable neighborhood, normalised to a fixed disc."

    ``"unique_cell_mean"`` (legacy GHSCI v0 parity): per sample point,
    walk the Dijkstra reach set; map every reached node back to its
    grid cell; deduplicate; take the **mean of those cells'
    pre-computed per-cell densities**. Reproduces the legacy formula
    in ``_11_neighbourhood_analysis.py``::

        grid.loc[unique(reached_cells), nh_fields].mean()

    The two formulas give the same number only when the network buffer
    covers exactly π · buffer_km² of homogeneous-density area; in
    practice the network-buffer-sum is ~55% of the unique-cell-mean
    because real urban network buffers cover ~half the geometric disc
    area. Pick ``"unique_cell_mean"`` for legacy parity (Boeing &
    Higgs 2022); ``"network_buffer_sum"`` is the network-distance-
    weighted modern variant.
    """

    @field_validator("accessibility_distance_m")
    @classmethod
    def _positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError(f"accessibility_distance_m must be > 0; got {value!r}")
        return value

    @field_validator("density_buffer_m")
    @classmethod
    def _density_buffer_positive(cls, value: float) -> float:
        """Codex slice-10.3 review #1 (HIGH): without this validator,
        ``density_buffer_m=0`` makes ``buffer_area_sqkm`` zero and
        crashes the first sample point with a div-by-zero during
        emission; negative values silently emit zero-valued ``ok``
        densities with the negative radius in lineage. Reject both
        at param-parse time."""
        if value <= 0 or not math.isfinite(value):
            raise ValueError(
                f"density_buffer_m must be a finite positive number; got {value!r}"
            )
        return value

    @model_validator(mode="after")
    def _density_config_complete(self) -> AccessibilityLoaderParams:
        """Codex slice-10.3 review #2 (MEDIUM): density emission is
        all-or-nothing. When ``target_year`` is set, ``grid_cells_crs``
        MUST be set too. The previous "silent skip when grid_cells_crs
        is None" path could leave a project with partial density
        config emitting zero observations and the indicator side
        silently scoring 0 — no signal to the operator that the
        config was incomplete."""
        if self.target_year is not None and self.grid_cells_crs is None:
            raise ValueError(
                "AccessibilityLoaderParams: target_year is set but "
                "grid_cells_crs is None. Density emission requires "
                "BOTH params (or NEITHER). Set grid_cells_crs to the "
                "upstream GridLoader's CRS — typically 'EPSG:4326' for "
                "v1 GridLoader — or unset target_year to disable "
                "density emission."
            )
        return self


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
        # Codex slice-10.3 round-2 #1: raster_grid is declared even
        # though it's only consumed by density emission (slice 10.3,
        # opt-in via target_year). The runner uses this list to
        # build the ``upstreams`` dict; without ``raster_grid`` here,
        # density-enabled params would still get
        # ``upstreams["raster_grid"] is None`` and silently skip the
        # density path. The runtime guard below (in derive) raises
        # loud if the upstream is absent at apply time. v2 is
        # raster-native (cells = pixels) — the legacy vector
        # GridLoader (integration_role="grid_cells") is not wired in
        # the v1 path.
        "raster_grid",
    ],
    # ``gtfs`` is optional: a project without GTFS still produces
    # walkable destinations. ``derive()`` already handles
    # ``upstreams["gtfs"] is None`` via the per-category skip
    # (see _DESTINATION_CATEGORIES filter loop). M10.7.3 wires
    # GtfsLoader; M10.7.2 leaves it absent.
    optional_upstream_loaders=["gtfs"],
    transformation_steps=["derive"],
    standardized_contract="vector_v1",
    parameters=AccessibilityLoaderParams,
    expectation_set=AccessibilityExpectations,
    # Per ``LoaderSpec.produces_observation_keys``: the static
    # declaration of every attribute_key this loader writes. The
    # 8 distance keys are the ``DESTINATION_CATEGORIES`` slugs (kept
    # in lockstep with the table above); the 2 density keys assume
    # the default ``density_buffer_m=1000`` (Family 2's catalog
    # contract). When an operator overrides the buffer the emitted
    # density keys carry that buffer instead, so the planner reads them
    # from ``dynamic_observation_keys`` (below) rather than this static
    # list — otherwise a non-default buffer silently de-schedules
    # Family 2/3 density indicators.
    produces_observation_keys=[
        "distance_to_nearest_fresh_food_market_m",
        "distance_to_nearest_convenience_m",
        "distance_to_nearest_public_transport_osm_m",
        "distance_to_nearest_public_open_space_any_m",
        "distance_to_nearest_public_open_space_large_m",
        "distance_to_nearest_pt_stop_m",
        "distance_to_nearest_pt_stop_with_headway_le_30min_m",
        "distance_to_nearest_pt_stop_with_headway_le_20min_m",
        "population_within_1000m_network_per_sqkm",
        "intersection_density_within_1000m_network_per_sqkm",
    ],
)
class AccessibilityLoader:
    """Computes per-sample-point distance to nearest destination
    across 8 categories via pandana's batch shortest-path engine."""

    @classmethod
    def dynamic_observation_keys(cls, params: dict[str, Any]) -> list[str]:
        """Per-instance density observation keys, derived from the
        configured ``density_buffer_m``.

        The density keys emitted by ``_compute_density_observations`` embed
        the buffer distance (``population_within_<buffer>m_network_per_sqkm``
        and the intersection-density counterpart). The static
        ``produces_observation_keys`` only declares the 1000m default, so the
        planner merges these (see
        ``resolver._resolve_schedulable_indicator_slugs``) to keep Family-2/3
        density indicators schedulable under a non-default buffer.
        """
        buffer_m = params.get("density_buffer_m", 1000.0)
        b = int(buffer_m)
        return [
            f"population_within_{b}m_network_per_sqkm",
            f"intersection_density_within_{b}m_network_per_sqkm",
        ]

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

        # Build the rustworkx graph + KDTree once; reuse across
        # all 8 categories. The mutate-restore super-source pattern
        # in _batch_nearest_distance keeps the graph clean between
        # categories, so this is a single allocation.
        rx_graph, _coords, kdtree = self._build_rx_network(graph)

        # Map each sample_point → nearest rustworkx node index via
        # the KDTree. Done once; reused across all categories.
        network_crs = self._network_crs(graph)
        sp_node_ids = self._map_sample_points_to_nodes(kdtree, sample_points)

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

            # Run rustworkx multi-source Dijkstra for this category.
            distances = self._batch_nearest_distance(
                rx_graph=rx_graph,
                kdtree=kdtree,
                destinations=destinations,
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

        # ----------------------------------------------------------
        # Slice 10.3 — density observations (population, intersection).
        # ----------------------------------------------------------
        # Two more observations per sample point land here:
        # - ``population_within_1000m_network_per_sqkm``
        # - ``intersection_density_within_1000m_network_per_sqkm``
        # Each computed via a bounded multi-source Dijkstra from the
        # sample point's snapped node, summing per-node attributes
        # over the reachable subgraph and dividing by the buffer area
        # (legacy convention: π × buffer_km² for the disc area;
        # matches pandana's disc-buffer normalization).
        if params.target_year is not None and params.grid_cells_crs is not None:
            grid_upstream = upstreams.get("raster_grid")
            # Codex slice-10.3 round-2 #1 (HIGH): the param-validator
            # enforces "target_year set ⇒ grid_cells_crs set" at
            # config-parse time, but the loader STILL needs the
            # grid_cells UPSTREAM to be wired in by the orchestrator
            # at apply time. Without grid_cells in upstreams, the
            # density path would silently emit zero observations
            # (the very failure mode the validator was trying to
            # prevent). Fail loud instead — this is an orchestration
            # contract bug, not a config typo.
            if grid_upstream is None:
                raise ValueError(
                    "AccessibilityLoader: density emission is enabled "
                    "(target_year + grid_cells_crs both set), but the "
                    "'raster_grid' upstream is missing from the apply "
                    "graph. Verify the orchestrator wires RasterGridLoader "
                    "ahead of AccessibilityLoader (it should — the "
                    "@source_loader spec declares 'raster_grid' as an "
                    "upstream dependency). File a bug if this is "
                    "reached through normal apply paths."
                )
            density_obs = self._compute_density_observations(
                ctx=ctx,
                rx_graph=rx_graph,
                kdtree=kdtree,
                sample_node_pairs=sp_node_ids,
                grid_upstream=grid_upstream,
                target_year=params.target_year,
                buffer_m=params.density_buffer_m,
                grid_cells_crs=params.grid_cells_crs,
                network_crs=network_crs,
                pop_attribute_key=params.pop_attribute_key,
                density_formula=params.density_formula,
                intersection_count_tolerance_m=params.intersection_count_tolerance_m,
                graph=graph,
            )
            observations.extend(density_obs)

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

    def _build_rx_network(self, graph: Any) -> tuple[Any, Any, Any]:
        """Convert the OSMnx MultiDiGraph into a
        ``rustworkx.PyGraph`` plus a KDTree over node coordinates
        for nearest-node lookup. Returns ``(rx_graph, node_coords,
        kdtree)`` where ``node_coords[i]`` is the (x, y) tuple of
        the rustworkx node at index ``i``.

        The PyGraph is undirected — pedestrian network distances
        are symmetric, and matches ``twoway=True`` we used in the
        pandana version. Edge weights are the OSMnx ``length``
        attribute (metres in the network's metric CRS); fall back
        to straight-line distance if missing."""
        import numpy as np
        import rustworkx as rx
        from scipy.spatial import KDTree

        rx_graph = rx.PyGraph(multigraph=False)
        # Map original osmnx node id → rustworkx node index.
        nid_to_idx: dict[Any, int] = {}
        coords: list[tuple[float, float]] = []
        for nid, data in graph.nodes(data=True):
            idx = rx_graph.add_node({"osmnx_id": nid})
            nid_to_idx[nid] = idx
            coords.append((data["x"], data["y"]))

        # Add edges. PyGraph.add_edge with multigraph=False
        # auto-deduplicates (or raises); we fold parallel edges
        # by keeping the shortest length, which is the legacy
        # convention (a pedestrian wouldn't pick a longer parallel).
        edge_min_len: dict[tuple[int, int], float] = {}
        for u, v, data in graph.edges(data=True):
            ui = nid_to_idx[u]
            vi = nid_to_idx[v]
            if ui == vi:
                continue
            key = (min(ui, vi), max(ui, vi))
            length = float(data.get("length", 0.0)) or self._edge_length(graph, u, v)
            cur = edge_min_len.get(key)
            if cur is None or length < cur:
                edge_min_len[key] = length
        for (a, b), length in edge_min_len.items():
            rx_graph.add_edge(a, b, length)

        coords_arr = np.array(coords, dtype=float)
        kdtree = KDTree(coords_arr) if len(coords_arr) > 0 else None
        return rx_graph, coords_arr, kdtree

    def _edge_length(self, graph: Any, u: Any, v: Any) -> float:
        """Fallback length: straight-line distance between node
        coords in metric CRS. Used only when the OSMnx edge dict
        is missing the ``length`` attribute (shouldn't happen for
        M8 NetworkLoader output, but defensive)."""
        u_data = graph.nodes[u]
        v_data = graph.nodes[v]
        return math.hypot(u_data["x"] - v_data["x"], u_data["y"] - v_data["y"])

    def _snap_points_to_nodes(
        self,
        kdtree: Any,
        points: list[shapely.geometry.Point],
    ) -> list[int]:
        """Snap each point to the nearest network-node index via
        the KDTree built alongside the rustworkx graph. Returns a
        list of rustworkx node indices, one per input point.
        ``[]`` when the network is empty (no nodes)."""
        if kdtree is None or not points:
            return []
        import numpy as np

        coords = np.array([(p.x, p.y) for p in points], dtype=float)
        _, indices = kdtree.query(coords, k=1)
        return [int(i) for i in np.atleast_1d(indices)]

    def _map_sample_points_to_nodes(
        self,
        kdtree: Any,
        sample_points: list[tuple[Any, shapely.geometry.Point]],
    ) -> list[tuple[Any, int]]:
        """Snap each sample point to its nearest network-node index.
        Returns ``[(sample_point_id, rx_node_idx), …]`` preserving
        the input order so downstream observation emission can
        zip-iterate."""
        idxs = self._snap_points_to_nodes(kdtree, [pt for _, pt in sample_points])
        return [
            (sp_id, idx) for (sp_id, _pt), idx in zip(sample_points, idxs, strict=False)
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
        rx_graph: Any,
        kdtree: Any,
        destinations: list[shapely.geometry.Point],
        max_distance_m: float,
    ) -> dict[int, float]:
        """Multi-source Dijkstra from POI-snapped network nodes.
        Returns ``{node_idx: distance_to_nearest_POI_m}`` for every
        node within ``max_distance_m`` of any POI.

        Uses the standard "virtual super-source" pattern: add a
        temporary node connected to every POI node with zero-weight
        edges, run bounded single-source Dijkstra from that
        super-source, drop the super-source from the result.
        Distance from super-source to any node = distance from
        nearest POI to that node (the super-source's cheapest path
        always traverses one zero-weight edge).

        The traversal is BOUNDED by ``max_distance_m`` via
        ``rustworkx.dijkstra_search`` + a cutoff visitor that
        raises ``PruneSearch`` once a vertex's finalized distance
        exceeds the radius — preventing wasted expansion across
        the rest of the connected component (codex slice-10.2
        round-2 #1 fix). Same bounded-search behavior pandana's
        ``nearest_pois(distance=max_distance_m)`` provides."""
        import rustworkx as rx
        from rustworkx.visit import DijkstraVisitor, PruneSearch

        # Snap each destination to its nearest network node.
        poi_node_idxs = self._snap_points_to_nodes(kdtree, destinations)
        if not poi_node_idxs:
            return {}

        class _CutoffVisitor(DijkstraVisitor):
            """Records vertex distances until they exceed
            ``cutoff``, then prunes that branch. Vertices beyond
            the cutoff are NOT recorded; the search ends naturally
            when no queued vertex remains under cutoff."""

            def __init__(self, cutoff: float) -> None:
                self.cutoff = cutoff
                self.distances: dict[int, float] = {}

            def discover_vertex(self, v: int, distance: float) -> None:
                if distance > self.cutoff:
                    raise PruneSearch
                self.distances[v] = float(distance)

        # Mutate-then-restore: add the virtual super-source +
        # zero-weight edges to all POI nodes, run bounded dijkstra,
        # then remove the super-source so the graph is reusable
        # across categories.
        super_idx = rx_graph.add_node({"super_source": True})
        super_edge_indices: list[int] = []
        for poi_idx in set(poi_node_idxs):
            edge_idx = rx_graph.add_edge(super_idx, poi_idx, 0.0)
            super_edge_indices.append(edge_idx)
        visitor = _CutoffVisitor(cutoff=max_distance_m)
        try:
            rx.dijkstra_search(rx_graph, [super_idx], lambda w: float(w), visitor)
        finally:
            for eidx in super_edge_indices:
                rx_graph.remove_edge_from_index(eidx)
            rx_graph.remove_node(super_idx)

        # Drop the super-source itself from the result; it was
        # discovered at distance 0.
        visitor.distances.pop(super_idx, None)
        return visitor.distances

    # ------------------------------------------------------------------
    # Slice 10.3 — density observations (population, intersection).
    # ------------------------------------------------------------------

    def _compute_density_observations(
        self,
        *,
        ctx: LoaderContext,
        rx_graph: Any,
        kdtree: Any,
        sample_node_pairs: list[tuple[Any, int]],
        grid_upstream: LoaderRunResult | None,
        target_year: int,
        buffer_m: float,
        grid_cells_crs: str,
        network_crs: str,
        pop_attribute_key: str | None = None,
        density_formula: Literal[
            "network_buffer_sum", "unique_cell_mean"
        ] = "network_buffer_sum",
        intersection_count_tolerance_m: float | None = None,
        graph: Any = None,
    ) -> list[ObservationWrite]:
        """Per sample point, compute neighborhood population +
        intersection density within ``buffer_m`` network distance.
        Returns ObservationWrites for both
        ``population_within_<buffer_m>m_network_per_sqkm`` and
        ``intersection_density_within_<buffer_m>m_network_per_sqkm``.

        Algorithm (matches pandana's ``aggregate(distance, type)`` /
        legacy v0 / Higgs et al. 2019):
        1. Pre-compute per-node population share by spatial-joining
           grid_cells (carrying ``population_total_<year>`` obs)
           against the network nodes; each cell's population is
           split equally across the network nodes that fall within
           it. Total population is preserved.
        2. Pre-compute per-node intersection flag (1 iff degree ≥ 3,
           else 0) — degree counted on the original undirected
           PyGraph.
        3. For each sample point: bounded Dijkstra from the snapped
           network node (cutoff = buffer_m). Sum population shares
           and intersection flags over the reachable node set.
        4. Divide by disc-buffer area (π × buffer_km²) to get
           density per km² — the Family 2 indicator-input shape.

        When grid_upstream is missing or empty, returns empty list
        (the indicator-side gate handles missing observations as
        score=0 / passes_threshold=False)."""
        if grid_upstream is None:
            return []
        (
            pop_per_node,
            int_flag_per_node,
            node_to_cells,
            cell_pop_per_sqkm,
            cell_int_per_sqkm,
        ) = self._build_density_node_attrs(
            rx_graph=rx_graph,
            kdtree=kdtree,
            grid_upstream=grid_upstream,
            target_year=target_year,
            grid_cells_crs=grid_cells_crs,
            network_crs=network_crs,
            pop_attribute_key=pop_attribute_key,
            intersection_count_tolerance_m=intersection_count_tolerance_m,
            graph=graph,
        )
        # Disc-buffer area in km² — matches pandana convention.
        buffer_km = buffer_m / 1000.0
        buffer_area_sqkm = math.pi * buffer_km * buffer_km
        # Output observation keys are distinct from the upstream-read
        # parameter ``pop_attribute_key`` — name them unambiguously to
        # avoid shadowing the caller-supplied selector.
        pop_obs_attribute_key = f"population_within_{int(buffer_m)}m_network_per_sqkm"
        int_obs_attribute_key = (
            f"intersection_density_within_{int(buffer_m)}m_network_per_sqkm"
        )

        out: list[ObservationWrite] = []
        for sp_id, source_node in sample_node_pairs:
            reachable = self._reachable_nodes(
                rx_graph, source_node, max_distance_m=buffer_m
            )
            if density_formula == "unique_cell_mean":
                # Legacy GHSCI v0 formula: mean of per-cell densities
                # over the unique cells touched by the reach set.
                # Reproduces ``grid.loc[unique(reached_cells), ...].mean()``
                # from ``_11_neighbourhood_analysis.py``. Cells with no
                # nodes inside don't appear in ``node_to_cells`` so they
                # can't be reached; cells with at least one node
                # contribute once regardless of how many nodes the
                # walk hit. A border node maps to every cell that covers
                # it, so union those cell lists.
                touched_cells = {
                    c for n in reachable if n in node_to_cells for c in node_to_cells[n]
                }
                if touched_cells:
                    pop_density_val = sum(
                        cell_pop_per_sqkm.get(c, 0.0) for c in touched_cells
                    ) / len(touched_cells)
                    int_density_val = sum(
                        cell_int_per_sqkm.get(c, 0.0) for c in touched_cells
                    ) / len(touched_cells)
                else:
                    pop_density_val = 0.0
                    int_density_val = 0.0
                lineage = {
                    "buffer_m": buffer_m,
                    "density_formula": "unique_cell_mean",
                    "unique_cells_in_reach": len(touched_cells),
                    "target_year": target_year,
                }
            else:
                pop_sum = sum(pop_per_node.get(n, 0.0) for n in reachable)
                int_count = sum(int_flag_per_node.get(n, 0) for n in reachable)
                pop_density_val = pop_sum / buffer_area_sqkm
                int_density_val = int_count / buffer_area_sqkm
                lineage = {
                    "buffer_m": buffer_m,
                    "buffer_area_sqkm": buffer_area_sqkm,
                    "density_formula": "network_buffer_sum",
                    "target_year": target_year,
                }
            out.append(
                ObservationWrite(
                    feature_id=sp_id,
                    source_id=ctx.source_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    attribute_key=pop_obs_attribute_key,
                    value_type="numeric",
                    value_numeric=float(pop_density_val),
                    unit="people_per_sqkm",
                    quality_flag="ok",
                    valid_from=ctx.started_at,
                    lineage_json=lineage,
                )
            )
            int_lineage = dict(lineage)
            int_lineage.pop("target_year", None)
            out.append(
                ObservationWrite(
                    feature_id=sp_id,
                    source_id=ctx.source_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    attribute_key=int_obs_attribute_key,
                    value_type="numeric",
                    value_numeric=float(int_density_val),
                    unit="intersections_per_sqkm",
                    quality_flag="ok",
                    valid_from=ctx.started_at,
                    lineage_json=int_lineage,
                )
            )
        return out

    def _build_density_node_attrs(
        self,
        *,
        rx_graph: Any,
        kdtree: Any,
        grid_upstream: LoaderRunResult,
        target_year: int,
        grid_cells_crs: str,
        network_crs: str,
        pop_attribute_key: str | None = None,
        intersection_count_tolerance_m: float | None = None,
        graph: Any = None,
    ) -> tuple[
        dict[int, float],
        dict[int, int],
        dict[int, Any],
        dict[Any, float],
        dict[Any, float],
    ]:
        """Pre-compute per-network-node and per-cell attribute maps
        used by both density formulas.

        Returns
        -------
        ``pop_per_node`` (modern formula): each grid_cell's pop split
        equally over its internal nodes (population-preserving).
        ``int_flag_per_node`` (modern formula): 1 iff degree ≥ 3 in
        the undirected PyGraph; else 0.
        ``node_to_cells`` (legacy formula): rx_node_idx → list of cell_ids
        that cover it (a node on a shared border belongs to several cells).
        ``cell_pop_per_sqkm`` (legacy formula): per-cell population
        density (people / km²), computed once from RasterGridLoader's
        ``attributes_json['area_km2']`` (Slice-5 precompute).
        ``cell_int_per_sqkm`` (legacy formula): per-cell intersection
        density (degree-≥3 nodes inside the cell / cell_area_km²).
        """
        pop_per_node: dict[int, float] = {}
        # Default intersection flag: per-node degree >= 3 in the
        # routable PyGraph (modern v2 definition).
        int_flag_per_node: dict[int, int] = {
            int(idx): (1 if rx_graph.degree(idx) >= 3 else 0)
            for idx in rx_graph.node_indices()
        }
        # Legacy GHSCI v0 intersection-count override. Replaces the
        # per-node-degree-≥3 flag with snap-to-network of clusters
        # returned by ``ox.consolidate_intersections(graph,
        # tolerance=..., rebuild_graph=False, dead_ends=False)``. The
        # OSMnx graph (parameter ``graph``) is the original NetworkX
        # MultiDiGraph that built rx_graph; ``ox.consolidate_intersections``
        # requires the NetworkX form, not rx_graph. We snap each
        # cluster point to its nearest network node (via the existing
        # KDTree) and set ``int_flag=1`` for those nodes only.
        if intersection_count_tolerance_m is not None and graph is not None:
            import osmnx as ox

            try:
                clusters = ox.consolidate_intersections(
                    graph,
                    tolerance=float(intersection_count_tolerance_m),
                    rebuild_graph=False,
                    dead_ends=False,
                )
            except Exception:
                clusters = None
            if clusters is not None and len(clusters) > 0:
                int_flag_per_node = dict.fromkeys(int_flag_per_node, 0)
                import numpy as np

                coords = np.array(
                    [(pt.x, pt.y) for pt in clusters.geometry], dtype=float
                )
                _, snap_idxs = kdtree.query(coords, k=1)
                for ni in np.atleast_1d(snap_idxs):
                    int_flag_per_node[int(ni)] = 1
        node_to_cells: dict[int, list[Any]] = {}
        cell_pop_per_sqkm: dict[Any, float] = {}
        cell_int_per_sqkm: dict[Any, float] = {}

        target_attribute = pop_attribute_key or f"population_total_{target_year}"
        cell_pop: dict[Any, float] = {}
        for obs in grid_upstream.applied.get("observations", []):
            if (
                getattr(obs, "attribute_key", None) == target_attribute
                and getattr(obs, "value_numeric", None) is not None
            ):
                cell_pop[obs.feature_id] = float(obs.value_numeric)
        if not cell_pop:
            return (
                pop_per_node,
                int_flag_per_node,
                node_to_cells,
                cell_pop_per_sqkm,
                cell_int_per_sqkm,
            )

        from shapely.strtree import STRtree

        node_indices = list(rx_graph.node_indices())
        node_points = [
            shapely.geometry.Point(*kdtree.data[idx]) for idx in node_indices
        ]
        node_tree = STRtree(node_points)

        for feat in grid_upstream.applied.get("features", []):
            if getattr(feat, "type_slug", None) != "grid_cell":
                continue
            cell_id = feat.id
            pop = cell_pop.get(cell_id)
            if pop is None:
                continue
            polygon = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
            polygon = _reproject_polygon(
                polygon, src_crs=grid_cells_crs, dst_crs=network_crs
            )
            candidate_idxs = node_tree.query(polygon, predicate="intersects")
            in_cell_node_idxs = [
                node_indices[int(ci)]
                for ci in candidate_idxs
                if polygon.covers(node_points[int(ci)])
            ]
            # Per-cell densities for legacy formula. Even cells with
            # no network nodes inside still contribute to the
            # per-cell-density tables — sample points OUTSIDE the
            # cell can reach into it via the network. The cell area
            # was precomputed by RasterGridLoader (Slice 5) as
            # ``attributes_json['area_km2']``.
            attrs = getattr(feat, "attributes_json", None) or {}
            area_km2 = attrs.get("area_km2")
            if area_km2 and area_km2 > 0:
                cell_pop_per_sqkm[cell_id] = pop / area_km2
                in_cell_int_count = sum(
                    1 for nidx in in_cell_node_idxs if int_flag_per_node[nidx] == 1
                )
                cell_int_per_sqkm[cell_id] = in_cell_int_count / area_km2
            if not in_cell_node_idxs:
                continue
            share = pop / len(in_cell_node_idxs)
            for nidx in in_cell_node_idxs:
                pop_per_node[int(nidx)] = pop_per_node.get(int(nidx), 0.0) + share
                # A node on a shared cell border is covered by every cell that
                # contains it; record all of them (deduped) rather than letting
                # the last cell processed win — otherwise unique_cell_mean
                # undercounts the cells in reach at borders.
                cells_for_node = node_to_cells.setdefault(int(nidx), [])
                if cell_id not in cells_for_node:
                    cells_for_node.append(cell_id)

        return (
            pop_per_node,
            int_flag_per_node,
            node_to_cells,
            cell_pop_per_sqkm,
            cell_int_per_sqkm,
        )

    def _reachable_nodes(
        self, rx_graph: Any, source_node: int, max_distance_m: float
    ) -> set[int]:
        """Bounded single-source Dijkstra from ``source_node``;
        returns the set of node indices reachable within
        ``max_distance_m`` (inclusive). Same PruneSearch visitor
        pattern as ``_batch_nearest_distance``."""
        import rustworkx as rx
        from rustworkx.visit import DijkstraVisitor, PruneSearch

        class _ReachVisitor(DijkstraVisitor):
            def __init__(self, cutoff: float) -> None:
                self.cutoff = cutoff
                self.reached: set[int] = set()

            def discover_vertex(self, v: int, distance: float) -> None:
                if distance > self.cutoff:
                    raise PruneSearch
                self.reached.add(int(v))

        visitor = _ReachVisitor(cutoff=max_distance_m)
        rx.dijkstra_search(rx_graph, [source_node], lambda w: float(w), visitor)
        return visitor.reached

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


def _reproject_polygon(
    geom: BaseGeometry, *, src_crs: str, dst_crs: str
) -> BaseGeometry:
    """Reproject any shapely geometry via shapely.ops.transform +
    pyproj. Used for grid_cell polygons in slice 10.3 density math
    (their polygons must come into the network CRS so we can
    intersect with metric-CRS network nodes)."""
    if src_crs == dst_crs:
        return geom
    from pyproj import Transformer

    transformer = Transformer.from_crs(src_crs, dst_crs, always_xy=True)
    return shapely.ops.transform(transformer.transform, geom)


__all__ = [
    "DESTINATION_CATEGORIES",
    "AccessibilityExpectations",
    "AccessibilityLoader",
    "AccessibilityLoaderParams",
]
