"""Tier 2 — accessibility producer indicators: the per-sample-point network
distance + density metrics that used to be ``AccessibilityLoader``.

The Dijkstra/density core was ported verbatim into free functions in
``ghsci.indicators.builtins.accessibility``; these tests exercise it directly
(predicate matching, multi-source Dijkstra, cutoff, graph restore, density node
attrs) plus the producer kernels end-to-end (FeatureInput/ObservationInput in →
``IndicatorResultRow`` out) and the per-project param channel
(the generic ``indicator_params_by_slug``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry as sg
import shapely.wkb
from pydantic import ValidationError

from ghsci.indicators.builtins.accessibility import (
    DESTINATION_CATEGORIES,
    DensityProducerParams,
    DistanceProducerParams,
    _batch_nearest_distance,
    _build_density_node_attrs,
    _build_rx_network,
    _density_kernel,
    _DestSpec,
    _distance_kernel,
    _interpolate_density,
    _interpolate_distance,
    _matches_predicate,
    _reproject,
    _SPEndpoints,
)
from ghsci.storage.ids import (
    DataSourceId,
    FeatureTypeId,
    IngestionRunId,
)
from ghsci.storage.interfaces.feature import FeatureRow

# ---------------------------------------------------------------------
# Param models.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_distance_params_reject_zero_or_negative() -> None:
    with pytest.raises(ValidationError):
        DistanceProducerParams(accessibility_distance_m=0)
    with pytest.raises(ValidationError):
        DistanceProducerParams(accessibility_distance_m=-1)


@pytest.mark.unit
def test_distance_params_default_is_1500m() -> None:
    assert DistanceProducerParams().accessibility_distance_m == 1500.0
    # Published GHSCI v0 default (flipped in the indicator-unification work).
    assert DistanceProducerParams().sample_point_snap == "two_node_interpolation"


@pytest.mark.unit
def test_density_params_reject_zero_or_negative_buffer() -> None:
    with pytest.raises(ValidationError):
        DensityProducerParams(density_buffer_m=0)
    with pytest.raises(ValidationError):
        DensityProducerParams(density_buffer_m=-100)


@pytest.mark.unit
def test_density_params_defaults() -> None:
    p = DensityProducerParams()
    assert p.density_buffer_m == 1000.0
    assert p.intersection_count_tolerance_m == 12.0
    assert p.sample_point_snap == "two_node_interpolation"


# ---------------------------------------------------------------------
# Destination categories cover the 8 Family-1 access scores.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_destination_categories_cover_all_8_distance_producers() -> None:
    expected = {
        "sp_distance_fresh_food_market_m",
        "sp_distance_convenience_m",
        "sp_distance_public_transport_osm_m",
        "sp_distance_public_open_space_any_m",
        "sp_distance_public_open_space_large_m",
        "sp_distance_pt_stop_m",
        "sp_distance_pt_stop_headway_le_30_m",
        "sp_distance_pt_stop_headway_le_20_m",
    }
    assert {d.producer_slug for d in DESTINATION_CATEGORIES} == expected


@pytest.mark.unit
def test_all_distance_producers_require_their_destination() -> None:
    """Every distance producer (incl. the GTFS ``pt_stop`` ones) marks its
    destination FeatureInput **required**. For GTFS that means a no-GTFS project
    (no ``pt_stop`` features) leaves the ``pt_gtfs_*`` chain *not scheduled*
    (no null rows); ``sp_access_pt_any_score`` keeps its GTFS input optional and
    falls back to OSM-only."""
    for d in DESTINATION_CATEGORIES:
        assert d.dest_required is True


# ---------------------------------------------------------------------
# Predicate matching (pure logic).
# ---------------------------------------------------------------------


def _fake_feat(*, type_slug: str, attrs: dict[str, Any]) -> Any:
    class _F:
        pass

    f = _F()
    f.type_slug = type_slug
    f.attributes_json = attrs
    f.geometry_wkb_hex = "010100000000000000000000000000000000000000"  # POINT(0 0)
    f.id = uuid4()
    return f


def _spec(**kw: Any) -> _DestSpec:
    base = dict(
        producer_slug="sp_distance_x_m",
        name="x",
        type_slug="poi",
        predicate_kind="all",
        criterion="",
        dest_required=True,
    )
    base.update(kw)
    return _DestSpec(**base)  # type: ignore[arg-type]


@pytest.mark.unit
def test_predicate_all_matches_every_feature() -> None:
    spec = _spec(type_slug="pt_stop", predicate_kind="all", criterion="")
    assert _matches_predicate(_fake_feat(type_slug="pt_stop", attrs={}), spec) is True


@pytest.mark.unit
def test_predicate_category_filters_by_category_id() -> None:
    spec = _spec(predicate_kind="category", criterion="fresh_food_market")
    match = _fake_feat(type_slug="poi", attrs={"category_id": "fresh_food_market"})
    no_match = _fake_feat(type_slug="poi", attrs={"category_id": "convenience"})
    assert _matches_predicate(match, spec) is True
    assert _matches_predicate(no_match, spec) is False


@pytest.mark.unit
def test_predicate_area_ha_ge_filters_at_threshold() -> None:
    spec = _spec(type_slug="open_space", predicate_kind="area_ha_ge", criterion="1.5")
    assert (
        _matches_predicate(
            _fake_feat(type_slug="open_space", attrs={"area_ha": 2.0}), spec
        )
        is True
    )
    assert (
        _matches_predicate(
            _fake_feat(type_slug="open_space", attrs={"area_ha": 0.5}), spec
        )
        is False
    )
    assert (
        _matches_predicate(
            _fake_feat(type_slug="open_space", attrs={"area_ha": 1.5}), spec
        )
        is True
    )


@pytest.mark.unit
def test_predicate_headway_le_excludes_null_and_above() -> None:
    spec = _spec(type_slug="pt_stop", predicate_kind="headway_le", criterion="20")
    assert (
        _matches_predicate(
            _fake_feat(type_slug="pt_stop", attrs={"headway_min": 10}), spec
        )
        is True
    )
    assert (
        _matches_predicate(
            _fake_feat(type_slug="pt_stop", attrs={"headway_min": 20}), spec
        )
        is True
    )
    assert (
        _matches_predicate(
            _fake_feat(type_slug="pt_stop", attrs={"headway_min": 30}), spec
        )
        is False
    )
    assert (
        _matches_predicate(
            _fake_feat(type_slug="pt_stop", attrs={"headway_min": None}), spec
        )
        is False
    )


# ---------------------------------------------------------------------
# CRS reprojection helper.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_reproject_noop_on_matching_crs() -> None:
    pt = sg.Point(12.5, 45.0)
    assert _reproject(pt, src_crs="EPSG:4326", dst_crs="EPSG:4326") is pt


@pytest.mark.unit
def test_reproject_4326_to_3857_changes_coords() -> None:
    out = _reproject(sg.Point(1.0, 0.0), src_crs="EPSG:4326", dst_crs="EPSG:3857")
    # 1° longitude at the equator is ~111319.49 m.
    assert out.x == pytest.approx(111319.49, abs=1.0)


# ---------------------------------------------------------------------
# rustworkx multi-source Dijkstra (ported core).
# ---------------------------------------------------------------------


def _line_graph(coords_lengths: list[tuple[int, float]]) -> Any:
    """Build a line MultiDiGraph: nodes at (x,0), consecutive edges of the given
    lengths. ``coords_lengths`` is ``[(x, edge_len_to_next), ...]``."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    for nid, (x, _len) in enumerate(coords_lengths, start=1):
        graph.add_node(nid, x=x, y=0)
    for nid in range(1, len(coords_lengths)):
        graph.add_edge(nid, nid + 1, length=coords_lengths[nid - 1][1])
    return graph


@pytest.mark.unit
def test_batch_nearest_distance_uses_multi_source_dijkstra() -> None:
    graph = _line_graph([(0, 100.0), (100, 100.0), (200, 100.0), (300, 0.0)])
    rx_graph, _, kdtree, _ = _build_rx_network(graph)
    distances = _batch_nearest_distance(
        rx_graph=rx_graph,
        kdtree=kdtree,
        destinations=[sg.Point(200, 0)],
        max_distance_m=1500,
    )
    osmnx_to_rx = {rx_graph[idx]["osmnx_id"]: idx for idx in rx_graph.node_indices()}
    assert distances[osmnx_to_rx[1]] == pytest.approx(200.0)
    assert distances[osmnx_to_rx[2]] == pytest.approx(100.0)
    assert distances[osmnx_to_rx[3]] == pytest.approx(0.0)
    assert distances[osmnx_to_rx[4]] == pytest.approx(100.0)


@pytest.mark.unit
def test_batch_nearest_distance_returns_min_across_sources() -> None:
    graph = _line_graph([(0, 50.0), (50, 50.0), (100, 50.0), (150, 50.0), (200, 0.0)])
    rx_graph, _, kdtree, _ = _build_rx_network(graph)
    distances = _batch_nearest_distance(
        rx_graph=rx_graph,
        kdtree=kdtree,
        destinations=[sg.Point(0, 0), sg.Point(200, 0)],
        max_distance_m=500,
    )
    osmnx_to_rx = {rx_graph[idx]["osmnx_id"]: idx for idx in rx_graph.node_indices()}
    assert distances[osmnx_to_rx[3]] == pytest.approx(100.0)
    assert distances[osmnx_to_rx[2]] == pytest.approx(50.0)
    assert distances[osmnx_to_rx[1]] == pytest.approx(0.0)
    assert distances[osmnx_to_rx[5]] == pytest.approx(0.0)


@pytest.mark.unit
def test_batch_nearest_distance_respects_cutoff() -> None:
    graph = _line_graph(
        [(0, 200.0), (200, 200.0), (400, 200.0), (600, 200.0), (800, 0.0)]
    )
    rx_graph, _, kdtree, _ = _build_rx_network(graph)
    distances = _batch_nearest_distance(
        rx_graph=rx_graph,
        kdtree=kdtree,
        destinations=[sg.Point(0, 0)],
        max_distance_m=500,
    )
    osmnx_to_rx = {rx_graph[idx]["osmnx_id"]: idx for idx in rx_graph.node_indices()}
    assert osmnx_to_rx[1] in distances
    assert osmnx_to_rx[3] in distances  # 400m
    assert osmnx_to_rx[4] not in distances  # 600m
    assert osmnx_to_rx[5] not in distances  # 800m


@pytest.mark.unit
def test_batch_nearest_distance_restores_graph_between_calls() -> None:
    """The mutate-restore super-source pattern leaves the shared graph clean so
    the sibling producers reusing one rx_graph see no pollution."""
    graph = _line_graph([(0, 100.0), (100, 100.0), (200, 0.0)])
    rx_graph, _, kdtree, _ = _build_rx_network(graph)
    n_nodes, n_edges = rx_graph.num_nodes(), rx_graph.num_edges()
    for _ in range(3):
        _batch_nearest_distance(
            rx_graph=rx_graph,
            kdtree=kdtree,
            destinations=[sg.Point(0, 0)],
            max_distance_m=500,
        )
    assert rx_graph.num_nodes() == n_nodes
    assert rx_graph.num_edges() == n_edges


@pytest.mark.unit
def test_batch_nearest_distance_dijkstra_is_bounded() -> None:
    """Bounded search via PruneSearch — a 50-node chain with a 200m cutoff must
    examine only a handful of edges, not the whole component."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    for i in range(50):
        graph.add_node(i, x=i * 100, y=0)
    for i in range(49):
        graph.add_edge(i, i + 1, length=100.0)
    rx_graph, _, kdtree, _ = _build_rx_network(graph)

    import rustworkx as rx_mod

    original_search = rx_mod.dijkstra_search
    calls = {"n": 0}

    def traced_search(g: Any, srcs: Any, fn: Any, vis: Any) -> Any:
        def counting_fn(w: Any) -> float:
            calls["n"] += 1
            return float(fn(w))

        return original_search(g, srcs, counting_fn, vis)

    rx_mod.dijkstra_search = traced_search
    try:
        distances = _batch_nearest_distance(
            rx_graph=rx_graph,
            kdtree=kdtree,
            destinations=[sg.Point(0, 0)],
            max_distance_m=200,
        )
    finally:
        rx_mod.dijkstra_search = original_search

    assert len(distances) == 3  # nodes 0, 1, 2 within 200m
    assert calls["n"] < 15


@pytest.mark.unit
def test_intersection_flag_uses_degree_ge_3() -> None:
    """An "intersection" is a node where ≥3 edges meet (Higgs et al. 2019)."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    for nid, x, y in [(0, 0, 0), (1, 100, 0), (2, -100, 0), (3, 0, 100)]:
        graph.add_node(nid, x=x, y=y)
    for u, v in [(0, 1), (0, 2), (0, 3)]:
        graph.add_edge(u, v, length=100.0)
    rx_graph, _, _, _ = _build_rx_network(graph)
    flags = {
        int(idx): (1 if rx_graph.degree(idx) >= 3 else 0)
        for idx in rx_graph.node_indices()
    }
    osmnx_to_rx = {rx_graph[idx]["osmnx_id"]: idx for idx in rx_graph.node_indices()}
    assert flags[osmnx_to_rx[0]] == 1  # degree 3
    assert flags[osmnx_to_rx[1]] == 0
    assert flags[osmnx_to_rx[2]] == 0
    assert flags[osmnx_to_rx[3]] == 0


# ---------------------------------------------------------------------
# Density node-attr precompute (ported core, no reprojection).
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_build_density_node_attrs_maps_nodes_and_cell_density() -> None:
    """Each in-cell network node maps to its (single) cell, and the cell carries
    its population density (pop / area) for the ``unique_cell_mean`` path."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    for nid, x, y in [(0, 0, 0), (1, 100, 0), (2, -100, 0), (3, 0, 100), (4, 0, -100)]:
        graph.add_node(nid, x=x, y=y)
    for u, v in [(0, 1), (0, 2), (0, 3), (0, 4)]:
        graph.add_edge(u, v, length=100.0)
    rx_graph, _, kdtree, _ = _build_rx_network(graph)

    cell_id = uuid4()
    cell = _grid_cell_feat(cell_id, sg.box(-200, -200, 200, 200), area_km2=0.16)

    node_to_cells, cell_pop_per_sqkm, _cell_int = _build_density_node_attrs(
        rx_graph=rx_graph,
        kdtree=kdtree,
        grid_cells=[cell],
        cell_pop={cell_id: 1000.0},
        grid_cells_crs="EPSG:3857",
        network_crs="EPSG:3857",
        intersection_count_tolerance_m=None,
        graph=graph,
    )
    # All 5 nodes fall in the one cell, each mapped single-valued to it.
    assert len(node_to_cells) == 5
    assert all(cells == [cell_id] for cells in node_to_cells.values())
    assert cell_pop_per_sqkm[cell_id] == pytest.approx(1000.0 / 0.16)


@pytest.mark.unit
def test_intersection_points_consolidates_clusters_to_centroids() -> None:
    """Published default: nearby intersection nodes merge into one cluster
    CENTROID point (legacy consolidation), not two; ``None`` falls back to the
    degree-≥3 node coordinates."""
    from ghsci.indicators.builtins.accessibility import _intersection_points
    from tests._support.network_graphs import two_centre_cluster_graph

    graph = two_centre_cluster_graph()
    rx_graph, _, kdtree, _ = _build_rx_network(graph)

    consolidated = _intersection_points(
        rx_graph=rx_graph,
        kdtree=kdtree,
        intersection_count_tolerance_m=12.0,
        graph=graph,
    )
    assert len(consolidated) == 1  # two centres < tolerance apart → one point
    assert consolidated[0][0] == pytest.approx(4.0, abs=1.0)  # cluster midpoint
    assert consolidated[0][1] == pytest.approx(0.0, abs=1.0)

    degree_based = _intersection_points(
        rx_graph=rx_graph,
        kdtree=kdtree,
        intersection_count_tolerance_m=None,
        graph=graph,
    )
    assert len(degree_based) == 2  # both centres are degree ≥ 3


@pytest.mark.unit
def test_cell_intersection_density_counts_centroid_points_per_cell() -> None:
    """Legacy ``ST_Contains`` semantics: the consolidated cluster CENTROID is
    counted in the cell that contains it — even when the cluster's member
    nodes straddle a cell boundary. (The former snap-to-node counting could
    misattribute the cluster to a neighbouring cell.)"""
    from tests._support.network_graphs import two_centre_cluster_graph

    graph = two_centre_cluster_graph()
    rx_graph, _, kdtree, _ = _build_rx_network(graph)

    # Boundary at x = 3: centre A (x=0) sits in cell_a, centre B (x=8) in
    # cell_b, the cluster centroid (x≈4) in cell_b only.
    cell_a_id, cell_b_id = uuid4(), uuid4()
    cell_a = _grid_cell_feat(cell_a_id, sg.box(-200, -200, 3, 200), area_km2=0.08)
    cell_b = _grid_cell_feat(cell_b_id, sg.box(3, -200, 200, 200), area_km2=0.08)

    _n2c, _cell_pop, cell_int = _build_density_node_attrs(
        rx_graph=rx_graph,
        kdtree=kdtree,
        grid_cells=[cell_a, cell_b],
        cell_pop={cell_a_id: 100.0, cell_b_id: 100.0},
        grid_cells_crs="EPSG:3857",
        network_crs="EPSG:3857",
        intersection_count_tolerance_m=12.0,
        graph=graph,
    )
    assert cell_int[cell_a_id] == pytest.approx(0.0)  # centroid not in A
    assert cell_int[cell_b_id] == pytest.approx(1.0 / 0.08)  # one point in B


# ---------------------------------------------------------------------
# Per-project param channel.
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_indicator_params_by_slug_overlays_overrides() -> None:
    """The generic per-indicator channel: each ``indicators.overrides[slug]`` is
    validated against the indicator's parameter model and merged over its
    (modern) defaults; a slug without an override or thematic seed gets no
    entry."""
    from ghsci.indicators.config import indicator_params_by_slug
    from ghsci.settings import IndicatorSettings
    from ghsci.testing import make_project_config

    cfg = make_project_config(
        indicators=IndicatorSettings(
            overrides={
                "sp_distance_convenience_m": {
                    "accessibility_distance_m": 500.0,
                    "sample_point_snap": "two_node_interpolation",
                },
                "sp_local_nh_avg_intersection_density": {
                    "intersection_count_tolerance_m": 12.0,
                },
            }
        ),
    )
    by_slug = indicator_params_by_slug(
        cfg,
        [
            "sp_distance_convenience_m",
            "sp_local_nh_avg_intersection_density",
            "population_per_sqkm",
        ],
    )
    # Override merged over model defaults → the full validated param set.
    dist = by_slug["sp_distance_convenience_m"]
    assert dist["accessibility_distance_m"] == 500.0
    assert dist["sample_point_snap"] == "two_node_interpolation"
    dens = by_slug["sp_local_nh_avg_intersection_density"]
    assert dens["intersection_count_tolerance_m"] == 12.0
    assert dens["density_buffer_m"] == 1000.0  # model default filled in
    # not overridden → published default (flipped in indicator-unification)
    assert dens["sample_point_snap"] == "two_node_interpolation"
    # Slug with no override → no entry (runs on spec defaults in the worker).
    assert "population_per_sqkm" not in by_slug


@pytest.mark.unit
def test_indicator_params_by_slug_seeds_intersection_tolerance() -> None:
    """``street_network.intersection_count_tolerance_m`` seeds every schedulable
    slug whose parameters model declares the field (density producers +
    intersection covariates) — no per-slug override required."""
    from ghsci.indicators.config import indicator_params_by_slug
    from ghsci.settings import StreetNetworkConfig
    from ghsci.testing import make_project_config

    cfg = make_project_config(
        street_network=StreetNetworkConfig(intersection_count_tolerance_m=None)
    )
    slugs = [
        "sp_local_nh_avg_pop_density",
        "sp_local_nh_avg_intersection_density",
        "intersection_count",
        "intersections_per_sqkm",
        "sp_distance_convenience_m",  # no such field → not seeded
        "population_per_sqkm",  # no parameters model → not seeded
    ]
    by_slug = indicator_params_by_slug(cfg, slugs)
    assert set(by_slug) == {
        "sp_local_nh_avg_pop_density",
        "sp_local_nh_avg_intersection_density",
        "intersection_count",
        "intersections_per_sqkm",
    }
    for slug, params in by_slug.items():
        assert params["intersection_count_tolerance_m"] is None, slug


@pytest.mark.unit
def test_indicator_override_wins_over_street_network_seed() -> None:
    """An explicit per-slug ``indicators.overrides`` entry beats the
    ``street_network`` seed for the same key."""
    from ghsci.indicators.config import indicator_params_by_slug
    from ghsci.settings import IndicatorSettings, StreetNetworkConfig
    from ghsci.testing import make_project_config

    cfg = make_project_config(
        street_network=StreetNetworkConfig(intersection_count_tolerance_m=30.0),
        indicators=IndicatorSettings(
            overrides={
                "intersection_count": {"intersection_count_tolerance_m": 5.0},
            }
        ),
    )
    by_slug = indicator_params_by_slug(
        cfg, ["intersection_count", "intersections_per_sqkm"]
    )
    assert by_slug["intersection_count"]["intersection_count_tolerance_m"] == 5.0
    # Sibling without an override keeps the seed.
    assert by_slug["intersections_per_sqkm"]["intersection_count_tolerance_m"] == 30.0


@pytest.mark.unit
def test_indicator_params_by_slug_rejects_bad_override() -> None:
    """Validation at plan time: an unknown param, a bad value, an override for a
    non-schedulable slug, or one targeting a no-parameter indicator all fail."""
    from ghsci.indicators.config import indicator_params_by_slug
    from ghsci.settings import IndicatorSettings
    from ghsci.storage.errors import UnresolvableConfigError
    from ghsci.testing import make_project_config

    slugs = ["sp_distance_convenience_m"]

    # Unknown param name (extra="forbid" on the model).
    bad_param = make_project_config(
        indicators=IndicatorSettings(
            overrides={"sp_distance_convenience_m": {"nope": 1}}
        )
    )
    with pytest.raises(UnresolvableConfigError):
        indicator_params_by_slug(bad_param, slugs)

    # Bad value (negative radius).
    bad_value = make_project_config(
        indicators=IndicatorSettings(
            overrides={"sp_distance_convenience_m": {"accessibility_distance_m": -1}}
        )
    )
    with pytest.raises(UnresolvableConfigError):
        indicator_params_by_slug(bad_value, slugs)

    # Override for a slug not in this run's schedulable set.
    not_scheduled = make_project_config(
        indicators=IndicatorSettings(
            overrides={"sp_distance_pt_stop_m": {"accessibility_distance_m": 500}}
        )
    )
    with pytest.raises(UnresolvableConfigError):
        indicator_params_by_slug(not_scheduled, slugs)


# ---------------------------------------------------------------------
# Producer kernels end-to-end (FeatureInput/ObservationInput → result rows).
#
# The kernels read the network sentinel via FeatureInput("network"); the graph
# is rebuilt from the GeoParquet the sentinel points at. We use a network in
# EPSG:4326 with integer node coords + explicit edge lengths so the destination
# reproject (curated 4326 → network CRS) is a no-op and the geometry is exact.
# ---------------------------------------------------------------------


def _feat(
    type_slug: str, geom: Any, *, attrs: dict[str, Any] | None = None, fid: Any = None
) -> FeatureRow:
    return FeatureRow(
        id=fid or uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug=type_slug,
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(geom).hex().upper(),
        name=None,
        source_record_ref=f"{type_slug}_{uuid4()}",
        attributes_json=attrs or {},
        valid_from=datetime.now(UTC),
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )


def _grid_cell_feat(
    fid: Any, poly: Any, *, area_km2: float | None = None
) -> FeatureRow:
    attrs = {"area_km2": area_km2} if area_km2 is not None else {}
    return _feat("grid_cell", poly, attrs=attrs, fid=fid)


def _network_sentinel(graph: Any, tmp_path: Path) -> FeatureRow:
    from ghsci.loaders.builtins._network_io import write_network_parquet

    nodes_path = tmp_path / "nodes.parquet"
    edges_path = tmp_path / "edges.parquet"
    write_network_parquet(graph, nodes_path, edges_path)
    return _feat(
        "network",
        sg.box(0, 0, 300, 300),
        attrs={
            "nodes_path": str(nodes_path),
            "edges_path": str(edges_path),
            "target_crs": graph.graph["crs"],
            "artifact_sha256": uuid4().hex,
        },
    )


def _crs4326_line_graph(coords_lengths: list[tuple[int, float]]) -> Any:
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:4326"
    for nid, (x, _len) in enumerate(coords_lengths, start=1):
        graph.add_node(nid, x=x, y=0)
    for nid in range(1, len(coords_lengths)):
        graph.add_edge(nid, nid + 1, length=coords_lengths[nid - 1][1])
    return graph


# ---------------------------------------------------------------------
# Two-node interpolation (legacy v0 parity helpers).
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_interpolate_distance_coincident_uses_that_node() -> None:
    node_d = {10: 200.0, 20: 50.0}
    # n1 coincident (offset 0) → node 10's distance directly.
    assert (
        _interpolate_distance(
            _SPEndpoints(n1_idx=10, n2_idx=20, n1_distance=0.0, n2_distance=40.0),
            node_d,
        )
        == 200.0
    )
    # n2 coincident → node 20's distance directly.
    assert (
        _interpolate_distance(
            _SPEndpoints(n1_idx=10, n2_idx=20, n1_distance=40.0, n2_distance=0.0),
            node_d,
        )
        == 50.0
    )


@pytest.mark.unit
def test_interpolate_distance_distant_takes_min_of_node_plus_offset() -> None:
    node_d = {10: 200.0, 20: 50.0}
    # min(200+10, 50+30) = min(210, 80) = 80.
    assert (
        _interpolate_distance(
            _SPEndpoints(n1_idx=10, n2_idx=20, n1_distance=10.0, n2_distance=30.0),
            node_d,
        )
        == 80.0
    )


@pytest.mark.unit
def test_interpolate_distance_drops_unreachable_side_and_nulls_when_both_unreachable() -> (
    None
):
    # Only n2 reachable → 50 + 30.
    assert (
        _interpolate_distance(
            _SPEndpoints(n1_idx=10, n2_idx=20, n1_distance=10.0, n2_distance=30.0),
            {20: 50.0},
        )
        == 80.0
    )
    # Neither endpoint reachable → None.
    assert (
        _interpolate_distance(
            _SPEndpoints(n1_idx=10, n2_idx=20, n1_distance=10.0, n2_distance=30.0), {}
        )
        is None
    )
    # Coincident node itself unreachable → None (no destination at that node).
    assert (
        _interpolate_distance(
            _SPEndpoints(n1_idx=10, n2_idx=20, n1_distance=0.0, n2_distance=40.0), {}
        )
        is None
    )


@pytest.mark.unit
def test_interpolate_density_proximity_weighted_mean() -> None:
    node_v = {10: (100.0, 5.0), 20: (200.0, 10.0)}
    # denom=40, w1=1-10/40=0.75, w2=1-30/40=0.25.
    # pop = 100*0.75 + 200*0.25 = 125; int = 5*0.75 + 10*0.25 = 6.25.
    pop, inter = _interpolate_density(
        _SPEndpoints(n1_idx=10, n2_idx=20, n1_distance=10.0, n2_distance=30.0), node_v
    )
    assert pop == pytest.approx(125.0)
    assert inter == pytest.approx(6.25)


@pytest.mark.unit
def test_interpolate_density_coincident_and_missing_sides() -> None:
    node_v = {10: (100.0, 5.0), 20: (200.0, 10.0)}
    # Coincident n1 → node 10 directly.
    assert _interpolate_density(
        _SPEndpoints(n1_idx=10, n2_idx=20, n1_distance=0.0, n2_distance=40.0), node_v
    ) == (100.0, 5.0)
    # Only one side has a value → that value (no weighting possible).
    assert _interpolate_density(
        _SPEndpoints(n1_idx=10, n2_idx=20, n1_distance=10.0, n2_distance=30.0),
        {20: (200.0, 10.0)},
    ) == (200.0, 10.0)
    # Neither side → None (caller falls back to the snapped node).
    assert (
        _interpolate_density(
            _SPEndpoints(n1_idx=10, n2_idx=20, n1_distance=10.0, n2_distance=30.0), {}
        )
        is None
    )


@pytest.mark.unit
def test_distance_kernel_two_node_adds_along_edge_offset(tmp_path: Path) -> None:
    """A mid-edge sample point: the nearest-node snap drops the along-edge
    offset; two_node_interpolation adds it (legacy v0). POI at node 3 (x=200);
    sample point at x=50 on edge 1-2 with 50 m offset to each endpoint."""
    graph = _crs4326_line_graph([(0, 100.0), (100, 100.0), (200, 0.0)])
    sentinel = _network_sentinel(graph, tmp_path)
    poi = _feat("poi", sg.Point(200, 0), attrs={"category_id": "convenience"})
    sp = _feat(
        "sample_point",
        sg.Point(50, 0),
        attrs={"n1": "1", "n2": "2", "n1_distance": 50.0, "n2_distance": 50.0},
    )
    dest = next(
        d
        for d in DESTINATION_CATEGORIES
        if d.producer_slug == "sp_distance_convenience_m"
    )
    inputs = {"network": [sentinel], "sample_points": [sp], "destinations": [poi]}

    # node1→POI = 200, node2→POI = 100. two_node: min(200+50, 100+50) = 150.
    two_node = list(
        _distance_kernel(
            inputs,
            DistanceProducerParams(sample_point_snap="two_node_interpolation"),
            dest,
        )
    )
    assert two_node[0].value == pytest.approx(150.0)
    # nearest_node snaps to a single node and uses its distance (no offset),
    # so the value differs from the interpolated one.
    nearest = list(
        _distance_kernel(
            inputs,
            DistanceProducerParams(sample_point_snap="nearest_node"),
            dest,
        )
    )
    assert nearest[0].value != pytest.approx(150.0)


@pytest.mark.unit
def test_distance_kernel_emits_numeric_rows(tmp_path: Path) -> None:
    """A distance producer over a real (rebuilt) network yields one numeric
    row per sample point = the network distance to the nearest destination."""
    graph = _crs4326_line_graph([(0, 100.0), (100, 100.0), (200, 100.0), (300, 0.0)])
    sentinel = _network_sentinel(graph, tmp_path)
    sp1 = _feat("sample_point", sg.Point(0, 0))  # node 1
    sp2 = _feat("sample_point", sg.Point(100, 0))  # node 2
    poi = _feat("poi", sg.Point(200, 0), attrs={"category_id": "convenience"})

    dest = next(
        d
        for d in DESTINATION_CATEGORIES
        if d.producer_slug == "sp_distance_convenience_m"
    )
    rows = list(
        _distance_kernel(
            {"network": [sentinel], "sample_points": [sp1, sp2], "destinations": [poi]},
            DistanceProducerParams(accessibility_distance_m=1500.0),
            dest,
        )
    )
    by_fid = {r.feature_id: r for r in rows}
    assert by_fid[sp1.id].value == pytest.approx(200.0)  # node1 → node3
    assert by_fid[sp2.id].value == pytest.approx(100.0)  # node2 → node3
    assert all(r.quality_flag == "ok" for r in rows)


@pytest.mark.unit
def test_distance_kernel_emits_null_rows_when_no_destinations(tmp_path: Path) -> None:
    """No destinations of the category (e.g. a no-GTFS project for pt_stop) →
    one null row per sample point (downstream scorer reads it as no access)."""
    graph = _crs4326_line_graph([(0, 100.0), (100, 0.0)])
    sentinel = _network_sentinel(graph, tmp_path)
    sp = _feat("sample_point", sg.Point(0, 0))

    dest = next(
        d for d in DESTINATION_CATEGORIES if d.producer_slug == "sp_distance_pt_stop_m"
    )
    rows = list(
        _distance_kernel(
            {"network": [sentinel], "sample_points": [sp], "destinations": []},
            DistanceProducerParams(),
            dest,
        )
    )
    assert len(rows) == 1
    assert rows[0].value is None
    assert rows[0].quality_flag == "null"


@pytest.mark.unit
def test_density_kernel_computes_population_density(tmp_path: Path) -> None:
    """Population density producer (``unique_cell_mean``): the mean of the
    densities of the cells reachable within the buffer. One cell of density
    1000/0.16."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:4326"
    for nid, x, y in [(0, 0, 0), (1, 100, 0), (2, -100, 0), (3, 0, 100), (4, 0, -100)]:
        graph.add_node(nid, x=x, y=y)
    for u, v in [(0, 1), (0, 2), (0, 3), (0, 4)]:
        graph.add_edge(u, v, length=100.0)
    sentinel = _network_sentinel(graph, tmp_path)

    sp = _feat("sample_point", sg.Point(0, 0))  # centre node
    cell_id = uuid4()
    cell = _grid_cell_feat(cell_id, sg.box(-200, -200, 200, 200), area_km2=0.16)

    rows = list(
        _density_kernel(
            {
                "network": [sentinel],
                "sample_points": [sp],
                "grid_cells": [cell],
                "pop": {cell_id: 1000.0},
            },
            DensityProducerParams(
                density_buffer_m=200.0,
                intersection_count_tolerance_m=None,
            ),
            "population",
        )
    )
    assert len(rows) == 1
    # The one reachable cell has density 1000/0.16 → the mean is that value.
    assert rows[0].value == pytest.approx(1000 / 0.16, rel=0.01)


@pytest.mark.unit
def test_density_kernel_computes_intersection_density(tmp_path: Path) -> None:
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:4326"
    for nid, x, y in [(0, 0, 0), (1, 100, 0), (2, -100, 0), (3, 0, 100), (4, 0, -100)]:
        graph.add_node(nid, x=x, y=y)
    for u, v in [(0, 1), (0, 2), (0, 3), (0, 4)]:
        graph.add_edge(u, v, length=100.0)
    sentinel = _network_sentinel(graph, tmp_path)

    sp = _feat("sample_point", sg.Point(0, 0))
    cell_id = uuid4()
    cell = _grid_cell_feat(cell_id, sg.box(-200, -200, 200, 200), area_km2=0.16)

    rows = list(
        _density_kernel(
            {
                "network": [sentinel],
                "sample_points": [sp],
                "grid_cells": [cell],
                "pop": {cell_id: 1000.0},
            },
            DensityProducerParams(
                density_buffer_m=200.0,
                intersection_count_tolerance_m=None,
            ),
            "intersection",
        )
    )
    # One reachable cell containing 1 intersection over 0.16 km² → density 1/0.16;
    # the mean over the single reachable cell is that value.
    assert rows[0].value == pytest.approx(1 / 0.16, rel=0.01)


@pytest.mark.unit
def test_density_producers_share_one_single_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both density producers (population + intersection) reuse a single
    memoized per-sample pass: the buffer Dijkstra (`_reachable_nodes`) runs once
    per *distinct* snapped node total — not once per sample point per producer.
    Guards the scalability win (no 2× density compute)."""
    import networkx as nx

    import ghsci.indicators.builtins.accessibility as acc

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:4326"
    for nid, x, y in [(0, 0, 0), (1, 100, 0), (2, -100, 0), (3, 0, 100), (4, 0, -100)]:
        graph.add_node(nid, x=x, y=y)
    for u, v in [(0, 1), (0, 2), (0, 3), (0, 4)]:
        graph.add_edge(u, v, length=100.0)
    sentinel = _network_sentinel(graph, tmp_path)

    # 3 sample points snapping to 2 distinct nodes: two near (0,0)→node0, one at
    # (100,0)→node1.
    sps = [
        _feat("sample_point", sg.Point(0, 0)),
        _feat("sample_point", sg.Point(5, 5)),
        _feat("sample_point", sg.Point(100, 0)),
    ]
    cell_id = uuid4()
    cell = _grid_cell_feat(cell_id, sg.box(-200, -200, 200, 200), area_km2=0.16)
    inputs = {
        "network": [sentinel],
        "sample_points": sps,
        "grid_cells": [cell],
        "pop": {cell_id: 1000.0},
    }
    # Counts the shared buffer-Dijkstra passes (independent of the density value).
    params = DensityProducerParams(
        density_buffer_m=200.0,
        intersection_count_tolerance_m=None,
    )

    # Fresh memo + a spy on the bounded Dijkstra.
    acc._DENSITY_PER_SAMPLE_CACHE.clear()
    calls = {"n": 0}
    orig = acc._reachable_nodes

    def _counting(*a: Any, **k: Any) -> Any:
        calls["n"] += 1
        return orig(*a, **k)

    monkeypatch.setattr(acc, "_reachable_nodes", _counting)

    pop_rows = list(_density_kernel(inputs, params, "population"))
    int_rows = list(_density_kernel(inputs, params, "intersection"))

    # One pass total: the buffer Dijkstra ran once per distinct snapped node (2),
    # NOT once per sample point (3) per producer (would be 6).
    assert calls["n"] == 2
    assert len(pop_rows) == len(int_rows) == 3
    # Sample points snapping to the same node get identical density values.
    pop_by_fid = {r.feature_id: r.value for r in pop_rows}
    assert pop_by_fid[sps[0].id] == pytest.approx(pop_by_fid[sps[1].id])


@pytest.mark.unit
def test_accessibility_core_has_no_io_or_config_imports() -> None:
    """The pure ``_accessibility_core`` must not import I/O (``_network_io``),
    config (``ghsci.settings``), or the indicator framework (``idl``) — those
    stay in the kernel layer. Guards the split's testability boundary. (Uses AST
    so module-local imports are caught and docstring mentions are not.)"""
    import ast

    import ghsci.indicators.builtins._accessibility_core as core

    tree = ast.parse(Path(core.__file__).read_text())
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(n.name for n in node.names)

    forbidden = ("_network_io", "ghsci.settings", "ghsci.indicators.idl")
    offenders = [m for m in imported if any(f in m for f in forbidden)]
    assert not offenders, f"_accessibility_core must not import: {offenders}"


# ---------------------------------------------------------------------
# Polygon destinations expand to boundary entry points (legacy aos_nodes).
# ---------------------------------------------------------------------


def _polygon_feat(polygon: Any, *, type_slug: str = "open_space") -> Any:
    class _F:
        pass

    f = _F()
    f.type_slug = type_slug
    f.attributes_json = {}
    f.geometry_wkb_hex = shapely.wkb.dumps(polygon).hex().upper()
    f.id = uuid4()
    return f


@pytest.mark.unit
def test_polygon_destination_expands_to_boundary_entry_points() -> None:
    """Published GHSCI methodology (legacy _06 aos_nodes): a park's access
    points are pseudo entry points every 20 m along its exterior ring — NOT
    its centroid. A centroid collapse overstates network distance in
    proportion to park size (Las Palmas: large-park access 0.38x legacy).

    400x400 m square ring in a metric CRS = 1600 m perimeter -> 80 entry
    points at 20 m spacing (+ the fraction-1.0 endpoint duplicating the
    start), all ON the ring, none at the centroid."""
    from ghsci.indicators.builtins.accessibility import _filter_destinations

    square = sg.box(0.0, 0.0, 400.0, 400.0)
    spec = _spec(type_slug="open_space", predicate_kind="all", criterion="")

    pts = list(
        _filter_destinations([_polygon_feat(square)], spec, "EPSG:3857", "EPSG:3857")
    )

    assert len(pts) == 81  # fractions 0, 20/1600, ..., 1.0 inclusive
    ring = square.exterior
    assert all(ring.distance(p) < 1e-6 for p in pts)
    centroid = square.centroid
    assert all(p.distance(centroid) > 100 for p in pts)


@pytest.mark.unit
def test_small_polygon_destination_yields_single_entry_point() -> None:
    """Perimeter < spacing (legacy generate_series(0,1,step>1) = {0}) -> one
    entry point at the ring start."""
    from ghsci.indicators.builtins.accessibility import _filter_destinations

    tiny = sg.box(0.0, 0.0, 3.0, 3.0)  # 12 m perimeter
    spec = _spec(type_slug="open_space", predicate_kind="all", criterion="")

    pts = list(
        _filter_destinations([_polygon_feat(tiny)], spec, "EPSG:3857", "EPSG:3857")
    )
    assert len(pts) == 1
    assert tiny.exterior.distance(pts[0]) < 1e-9


@pytest.mark.unit
def test_point_destinations_pass_through_unexpanded() -> None:
    from ghsci.indicators.builtins.accessibility import _filter_destinations

    spec = _spec(type_slug="poi", predicate_kind="all", criterion="")
    pts = list(
        _filter_destinations(
            [_fake_feat(type_slug="poi", attrs={})], spec, "EPSG:3857", "EPSG:3857"
        )
    )
    assert len(pts) == 1
