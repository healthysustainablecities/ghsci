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

import math
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry as sg
import shapely.wkb
from pydantic import ValidationError

from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators._input_resolver import point_features_of
from ghsci.indicators._result_writer import batch_rows
from ghsci.indicators.builtins._accessibility_config import SAMPLE_POINT_KEYS
from ghsci.indicators.builtins._accessibility_core import _batch_nearest_distance
from ghsci.indicators.builtins.accessibility import (
    DensityProducerParams,
    DistanceProducerParams,
    _build_density_node_attrs,
    _build_edge_index_tables,
    _build_rx_network_tables,
    _density_kernel,
    _distance_kernel,
    _interpolate_density,
    _matches_predicate,
    _reproject,
    _SPEndpoints,
)
from ghsci.indicators.builtins.destinations import (
    ROUTED,
    Access,
    Destination,
    distance_slug,
    score_slug,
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


def _points(rows: list[Any]) -> Any:
    """Sample-point rows as the ``points`` projection the resolver hands over."""
    return point_features_of(rows, SAMPLE_POINT_KEYS)


def _rows(output: Any) -> list[Any]:
    """The rows a producer's batch stands for (a list passes through)."""
    return output if isinstance(output, list) else batch_rows(output)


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
def test_destination_categories_cover_all_routing_destinations() -> None:
    """The full table serves the fused grid slugs and the sample-point distance
    producers alike: all 15 destinations."""
    expected = {
        "sp_distance_fresh_food_market_m",
        "sp_distance_convenience_m",
        "sp_distance_pt_osm_any_m",
        "sp_distance_public_open_space_any_m",
        "sp_distance_public_open_space_large_m",
        "sp_distance_pt_gtfs_any_m",
        "sp_distance_pt_gtfs_freq_30_m",
        "sp_distance_pt_gtfs_freq_20_m",
        "sp_distance_large_public_green_space_m",
        *(
            f"sp_distance_{k}_m"
            for k in ("restaurant", "cafe", "food_court", "fast_food", "pub", "bar")
        ),
    }
    assert {distance_slug(d.key) for d in ROUTED} == expected


@pytest.mark.unit
def test_every_minted_distance_pairs_with_a_score_and_vice_versa() -> None:
    """The score↔distance pairing invariant: every registered sp_distance
    producer feeds exactly one sp_access score, and every score's declared
    dependency is a registered producer. A producer without its score, or a
    score without its producer, fails here by name."""
    from ghsci.indicators import indicator_registry

    registered = {
        s.slug
        for s in indicator_registry.all_specs()
        if s.slug.startswith("sp_distance_")
    }
    score_deps = {
        indicator_registry.get_spec(score_slug(d.key))
        .inputs["distance_m"]
        .dependency_indicator_slug
        for d in ROUTED
    }
    assert registered == score_deps
    table = {distance_slug(d.key) for d in ROUTED}
    assert table == registered


@pytest.mark.unit
def test_each_score_reads_its_own_distance_and_each_distance_its_own_destinations() -> (
    None
):
    """The eight categories, end to end: which destinations a distance is measured to,
    and which distance a score reads. Includes the three the 2026-09 orphan cut retired
    and S2.6 restored (large public open space, stops with service every 30 and 20
    minutes)."""
    from ghsci.indicators import indicator_registry

    assert {
        distance_slug(d.key): (d.type_slug, d.predicate_kind, d.criterion)
        for d in ROUTED
    } == {
        "sp_distance_fresh_food_market_m": ("poi", "category", "fresh_food_market"),
        "sp_distance_convenience_m": ("poi", "category", "convenience"),
        "sp_distance_pt_osm_any_m": ("poi", "category", "pt_any"),
        "sp_distance_public_open_space_any_m": ("open_space", "all", ""),
        "sp_distance_public_open_space_large_m": ("open_space", "area_ha_ge", "1.5"),
        "sp_distance_pt_gtfs_any_m": ("pt_stop", "all", ""),
        "sp_distance_pt_gtfs_freq_30_m": ("pt_stop", "headway_le", "30"),
        "sp_distance_pt_gtfs_freq_20_m": ("pt_stop", "headway_le", "20"),
        "sp_distance_large_public_green_space_m": (
            "open_space",
            "area_ha_at_least",
            "1.0",
        ),
        **{
            f"sp_distance_{k}_m": ("poi", "category", k)
            for k in ("restaurant", "cafe", "food_court", "fast_food", "pub", "bar")
        },
    }
    assert {
        score_slug(d.key): indicator_registry.get_spec(score_slug(d.key))
        .inputs["distance_m"]
        .dependency_indicator_slug
        for d in ROUTED
    } == {
        "sp_access_fresh_food_market_score": "sp_distance_fresh_food_market_m",
        "sp_access_convenience_score": "sp_distance_convenience_m",
        "sp_access_pt_osm_any_score": "sp_distance_pt_osm_any_m",
        "sp_access_public_open_space_any_score": "sp_distance_public_open_space_any_m",
        "sp_access_pt_gtfs_any_score": "sp_distance_pt_gtfs_any_m",
        "sp_access_public_open_space_large_score": "sp_distance_public_open_space_large_m",
        "sp_access_pt_gtfs_freq_30_score": "sp_distance_pt_gtfs_freq_30_m",
        "sp_access_pt_gtfs_freq_20_score": "sp_distance_pt_gtfs_freq_20_m",
        "sp_access_large_public_green_space_score": (
            "sp_distance_large_public_green_space_m"
        ),
        **{
            f"sp_access_{k}_score": f"sp_distance_{k}_m"
            for k in ("restaurant", "cafe", "food_court", "fast_food", "pub", "bar")
        },
    }


@pytest.mark.unit
def test_all_distance_producers_require_their_destination() -> None:
    """Every distance producer (incl. the GTFS ``pt_stop`` ones) marks its
    destination FeatureInput **required**. For GTFS that means a no-GTFS project
    (no ``pt_stop`` features) leaves the ``pt_gtfs_*`` chain *not scheduled*
    (no null rows); ``sp_access_pt_any_score`` keeps its GTFS input optional and
    falls back to OSM-only."""
    from ghsci.indicators import indicator_registry

    for d in ROUTED:
        spec = indicator_registry.get_spec(distance_slug(d.key))
        assert spec.inputs["destinations"].required is True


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


def _spec(**kw: Any) -> Destination:
    # A routed destination: ``access`` is what makes a registry row produce one.
    base = dict(
        key="x",
        type_slug="poi",
        predicate_kind="all",
        criterion="",
        access=Access(phrase="x", label="x", summary="x"),
    )
    base.update(kw)
    return Destination(**base)  # type: ignore[arg-type]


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


def _tables(
    nodes: list[tuple[Any, float, float]],
    edges: list[tuple[Any, Any, float, Any]],
) -> Any:
    """Canonical ``network_v1`` tables — the shape the engine actually routes on.

    These fixtures used to build an OSMnx ``MultiDiGraph`` and feed it to a
    graph-shaped builder that production stopped calling when routing moved to
    the canonical tables. Same numbers, different code path: the suite was
    certifying a build nothing shipped. ``geometry`` may be ``None``, which is
    how the straight u→v synthesis branch gets exercised.
    """
    import pandas as pd

    return SimpleNamespace(
        nodes=pd.DataFrame(
            {
                "osmid": [n for n, _x, _y in nodes],
                "x": [x for _n, x, _y in nodes],
                "y": [y for _n, _x, y in nodes],
            }
        ),
        edges=pd.DataFrame(
            [
                {"u": u, "v": v, "key": 0, "length": length, "geometry": geom}
                for u, v, length, geom in edges
            ]
        ),
    )


def _line_tables(coords_lengths: list[tuple[int, float]]) -> Any:
    """A line network: nodes at (x, 0), consecutive edges of the given lengths.
    ``coords_lengths`` is ``[(x, edge_len_to_next), ...]``.

    Edges carry NO ``geometry``, so the edge index synthesizes a straight u→v
    line for each — always forward. Anything testing the geometry-orientation
    branch must build its own edges (see ``_ring_tables``)."""
    return _tables(
        [(nid, x, 0.0) for nid, (x, _len) in enumerate(coords_lengths, start=1)],
        [
            (nid, nid + 1, coords_lengths[nid - 1][1], None)
            for nid in range(1, len(coords_lengths))
        ],
    )


def _ring_tables(poly: Any) -> Any:
    """A network whose edges ARE the polygon's exterior sides, each with a real
    ``geometry``. Every entry point ``_polygon_entry_points`` generates then lies ON the
    network, so the 30 m gate in ``_filter_destinations`` keeps all of them — letting the
    entry-point-expansion tests assert spacing without the gate confounding the count."""
    corners = list(poly.exterior.coords)[:-1]  # drop the closing repeat
    return _tables(
        [(nid, x, y) for nid, (x, y) in enumerate(corners, start=1)],
        [
            (
                i,
                i % len(corners) + 1,
                math.dist(corners[i - 1], corners[i % len(corners)]),
                sg.LineString([corners[i - 1], corners[i % len(corners)]]),
            )
            for i in range(1, len(corners) + 1)
        ],
    )


def _edge_index_for(tables: Any) -> Any:
    _rx, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    return _build_edge_index_tables(tables, nid_to_idx)


@pytest.mark.unit
def test_batch_nearest_distance_uses_multi_source_dijkstra() -> None:
    tables = _line_tables([(0, 100.0), (100, 100.0), (200, 100.0), (300, 0.0)])
    rx_graph, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    edge_index = _build_edge_index_tables(tables, nid_to_idx)
    distances = _batch_nearest_distance(
        rx_graph=rx_graph,
        edge_index=edge_index,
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
    tables = _line_tables([(0, 50.0), (50, 50.0), (100, 50.0), (150, 50.0), (200, 0.0)])
    rx_graph, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    edge_index = _build_edge_index_tables(tables, nid_to_idx)
    distances = _batch_nearest_distance(
        rx_graph=rx_graph,
        edge_index=edge_index,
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
    tables = _line_tables(
        [(0, 200.0), (200, 200.0), (400, 200.0), (600, 200.0), (800, 0.0)]
    )
    rx_graph, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    edge_index = _build_edge_index_tables(tables, nid_to_idx)
    distances = _batch_nearest_distance(
        rx_graph=rx_graph,
        edge_index=edge_index,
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
    """The search never touches the shared graph: its super-source is a row
    appended to a CSR copy, so the sibling producers reusing one rx_graph see
    no pollution."""
    tables = _line_tables([(0, 100.0), (100, 100.0), (200, 0.0)])
    rx_graph, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    edge_index = _build_edge_index_tables(tables, nid_to_idx)
    n_nodes, n_edges = rx_graph.num_nodes(), rx_graph.num_edges()
    for _ in range(3):
        _batch_nearest_distance(
            rx_graph=rx_graph,
            edge_index=edge_index,
            destinations=[sg.Point(0, 0)],
            max_distance_m=500,
        )
    assert rx_graph.num_nodes() == n_nodes
    assert rx_graph.num_edges() == n_edges


@pytest.mark.unit
def test_batch_nearest_distance_dijkstra_is_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bounded search: the radius reaches scipy's Dijkstra as ``limit``, so a
    50-node chain with a 200 m cutoff stops at the cutoff instead of settling
    the whole component."""
    import scipy.sparse.csgraph as csgraph

    tables = _tables(
        [(i, i * 100.0, 0.0) for i in range(50)],
        [(i, i + 1, 100.0, None) for i in range(49)],
    )
    rx_graph, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    edge_index = _build_edge_index_tables(tables, nid_to_idx)

    real_dijkstra = csgraph.dijkstra
    limits: list[float] = []

    def traced_dijkstra(*args: Any, **kwargs: Any) -> Any:
        limits.append(kwargs["limit"])
        return real_dijkstra(*args, **kwargs)

    monkeypatch.setattr(csgraph, "dijkstra", traced_dijkstra)
    distances = _batch_nearest_distance(
        rx_graph=rx_graph,
        edge_index=edge_index,
        destinations=[sg.Point(0, 0)],
        max_distance_m=200,
    )

    assert len(distances) == 3  # nodes 0, 1, 2 within 200m
    assert limits == [200]


@pytest.mark.unit
def test_intersection_flag_uses_degree_ge_3() -> None:
    """An "intersection" is a node where ≥3 edges meet (Higgs et al. 2019)."""
    tables = _tables(
        [(0, 0.0, 0.0), (1, 100.0, 0.0), (2, -100.0, 0.0), (3, 0.0, 100.0)],
        [(0, 1, 100.0, None), (0, 2, 100.0, None), (0, 3, 100.0, None)],
    )
    rx_graph, _, _ = _build_rx_network_tables(tables)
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
    from tests._support.network_graphs import rx_primitives_from_graph

    rx_graph, kdtree, _nid_to_idx = rx_primitives_from_graph(graph)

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
    from tests._support.network_graphs import (
        rx_primitives_from_graph,
        two_centre_cluster_graph,
    )

    graph = two_centre_cluster_graph()
    rx_graph, kdtree, _nid_to_idx = rx_primitives_from_graph(graph)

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
    from tests._support.network_graphs import (
        rx_primitives_from_graph,
        two_centre_cluster_graph,
    )

    graph = two_centre_cluster_graph()
    rx_graph, kdtree, _nid_to_idx = rx_primitives_from_graph(graph)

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
        "grid_intersection_count",
        "sp_distance_convenience_m",  # no such field → not seeded
        "population_per_sqkm",  # no parameters model → not seeded
        # A ratio of the stored count and area: the tolerance is the count's.
        "intersections_per_sqkm",  # no parameters model → not seeded
    ]
    by_slug = indicator_params_by_slug(cfg, slugs)
    assert set(by_slug) == {
        "sp_local_nh_avg_pop_density",
        "sp_local_nh_avg_intersection_density",
        "intersection_count",
        "grid_intersection_count",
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
        cfg, ["intersection_count", "grid_intersection_count"]
    )
    assert by_slug["intersection_count"]["intersection_count_tolerance_m"] == 5.0
    # Sibling without an override keeps the seed.
    assert by_slug["grid_intersection_count"]["intersection_count_tolerance_m"] == 30.0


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
            overrides={"sp_distance_pt_gtfs_any_m": {"accessibility_distance_m": 500}}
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
    from ghsci.spatial.network_io import write_network_parquet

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


def _interpolate_distance(
    endpoints: _SPEndpoints, node_distances: dict[int, float]
) -> float | None:
    """The per-point interpolation ``_sample_distances`` replaced (oracle)."""
    n1_d = (
        node_distances.get(endpoints.n1_idx) if endpoints.n1_idx is not None else None
    )
    n2_d = (
        node_distances.get(endpoints.n2_idx) if endpoints.n2_idx is not None else None
    )
    if endpoints.n1_distance == 0:
        return n1_d
    if endpoints.n2_distance == 0:
        return n2_d
    parts = []
    if n1_d is not None:
        parts.append(n1_d + endpoints.n1_distance)
    if n2_d is not None:
        parts.append(n2_d + endpoints.n2_distance)
    return min(parts) if parts else None


def _distance_of(endpoints: _SPEndpoints, node_d: dict[int, float]) -> float | None:
    """``_sample_distances`` for one point on a 32-node graph (None = beyond reach)."""
    import numpy as np

    from ghsci.indicators.builtins.accessibility import (
        _sample_arrays,
        _sample_distances,
    )

    nodes = np.full(32, np.inf)
    for node, d in node_d.items():
        nodes[node] = d
    samples = _sample_arrays([("sp", 0)], {"sp": endpoints})
    d = float(_sample_distances(nodes, samples, two_node=True)[0])
    return None if math.isinf(d) else d


@pytest.mark.unit
def test_interpolate_distance_coincident_uses_that_node() -> None:
    node_d = {10: 200.0, 20: 50.0}
    # n1 coincident (offset 0) → node 10's distance directly; n2 likewise.
    assert _distance_of(_SPEndpoints(10, 20, 0.0, 40.0), node_d) == 200.0
    assert _distance_of(_SPEndpoints(10, 20, 40.0, 0.0), node_d) == 50.0


@pytest.mark.unit
def test_interpolate_distance_distant_takes_min_of_node_plus_offset() -> None:
    # min(200+10, 50+30) = min(210, 80) = 80.
    assert _distance_of(_SPEndpoints(10, 20, 10.0, 30.0), {10: 200.0, 20: 50.0}) == 80.0


@pytest.mark.unit
def test_interpolate_distance_drops_unreachable_side_and_nulls_when_both_unreachable() -> (
    None
):
    # Only n2 reachable → 50 + 30; neither → None; coincident node unreachable → None.
    assert _distance_of(_SPEndpoints(10, 20, 10.0, 30.0), {20: 50.0}) == 80.0
    assert _distance_of(_SPEndpoints(10, 20, 10.0, 30.0), {}) is None
    assert _distance_of(_SPEndpoints(10, 20, 0.0, 40.0), {}) is None


@pytest.mark.unit
@pytest.mark.parametrize("two_node", [True, False], ids=["two-node", "nearest-node"])
def test_sample_distances_match_the_per_point_interpolation(two_node: bool) -> None:
    """Every point at once equals the per-point loop the distance producer ran:
    endpoints outside the graph, offsets of zero, unreachable nodes, points
    without endpoint metadata, and ties between the two endpoints."""
    import random

    import numpy as np

    from ghsci.indicators.builtins.accessibility import (
        _sample_arrays,
        _sample_distances,
    )

    rng = random.Random(7)
    n_nodes = 400
    node_d = {
        n: rng.choice([float(rng.randint(0, 900)), rng.uniform(0, 1500)])
        for n in range(n_nodes)
        if rng.random() < 0.7
    }
    nodes = np.full(n_nodes, np.inf)
    for node, d in node_d.items():
        nodes[node] = d
    sp_node_ids = [(f"sp{i}", rng.randrange(n_nodes)) for i in range(5000)]
    endpoints: dict[Any, _SPEndpoints] = {}
    for sp_id, _node in sp_node_ids:
        if rng.random() < 0.1:
            continue  # no endpoint metadata: the snapped node's distance
        endpoints[sp_id] = _SPEndpoints(
            n1_idx=None if rng.random() < 0.05 else rng.randrange(n_nodes),
            n2_idx=None if rng.random() < 0.05 else rng.randrange(n_nodes),
            n1_distance=rng.choice(
                [0.0, float(rng.randint(1, 60)), rng.uniform(0, 80), math.nan]
            ),
            n2_distance=rng.choice(
                [0.0, float(rng.randint(1, 60)), rng.uniform(0, 80), math.nan]
            ),
        )

    expected: list[float | None] = []
    for sp_id, node in sp_node_ids:
        e = endpoints.get(sp_id) if two_node else None
        expected.append(
            _interpolate_distance(e, node_d) if e is not None else node_d.get(node)
        )
    got = _sample_distances(
        nodes, _sample_arrays(sp_node_ids, endpoints), two_node=two_node
    ).tolist()

    def comparable(d: float | None) -> Any:
        return "nan" if d is not None and math.isnan(d) else d

    # A NaN offset (corrupt metadata) gives a NaN distance where the loop did
    # (the worker then rejects it) and drops out where the loop dropped it.
    assert [comparable(None if math.isinf(d) else d) for d in got] == [
        comparable(d) for d in expected
    ]
    assert any(d is None for d in expected) and any(d is not None for d in expected)
    assert not two_node or any(d is not None and math.isnan(d) for d in expected)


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
def test_interpolate_density_lets_a_known_endpoint_stand_in_for_an_unknown_one() -> (
    None
):
    """Per field: an endpoint whose density is NaN (no reached cell with a value)
    gives way to the other, rather than dragging the weighted mean to NaN or (as
    legacy's grouped sum does) shrinking it to the known endpoint's weighted share."""
    nan = float("nan")
    ends = _SPEndpoints(n1_idx=10, n2_idx=20, n1_distance=10.0, n2_distance=30.0)
    pop, inter = _interpolate_density(ends, {10: (nan, 5.0), 20: (200.0, 10.0)})
    assert pop == 200.0
    assert inter == pytest.approx(6.25)
    both_unknown = _interpolate_density(ends, {10: (nan, 5.0), 20: (nan, 10.0)})
    assert both_unknown is not None and math.isnan(both_unknown[0])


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
    dest = next(d for d in ROUTED if d.key == "convenience")
    inputs = {
        "network": [sentinel],
        "sample_points": _points([sp]),
        "destinations": [poi],
    }

    # node1→POI = 200, node2→POI = 100. two_node: min(200+50, 100+50) = 150.
    two_node = _rows(
        _distance_kernel(
            inputs,
            DistanceProducerParams(sample_point_snap="two_node_interpolation"),
            dest,
        )
    )
    assert two_node[0].value == pytest.approx(150.0)
    # nearest_node snaps to a single node and uses its distance (no offset),
    # so the value differs from the interpolated one.
    nearest = _rows(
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

    dest = next(d for d in ROUTED if d.key == "convenience")
    rows = _rows(
        _distance_kernel(
            {
                "network": [sentinel],
                "sample_points": _points([sp1, sp2]),
                "destinations": [poi],
            },
            DistanceProducerParams(accessibility_distance_m=1500.0),
            dest,
        )
    )
    by_fid = {r.feature_id: r for r in rows}
    assert by_fid[sp1.id].value == pytest.approx(200.0)  # node1 → node3
    assert by_fid[sp2.id].value == pytest.approx(100.0)  # node2 → node3
    assert all(r.quality_flag == "ok" for r in rows)


@pytest.mark.unit
def test_distance_kernel_nulls_a_point_beyond_the_search_radius(tmp_path: Path) -> None:
    """A destination exists but is out of reach for one point: that point's
    row is null with reason ``beyond_max_distance``, the other keeps its
    distance, flag and lineage."""
    graph = _crs4326_line_graph([(0, 100.0), (100, 100.0), (200, 100.0), (300, 0.0)])
    sentinel = _network_sentinel(graph, tmp_path)
    near = _feat("sample_point", sg.Point(100, 0))  # 100 m from the POI
    far = _feat("sample_point", sg.Point(0, 0))  # 200 m from the POI
    poi = _feat("poi", sg.Point(200, 0), attrs={"category_id": "convenience"})
    dest = next(d for d in ROUTED if d.key == "convenience")

    rows = _rows(
        _distance_kernel(
            {
                "network": [sentinel],
                "sample_points": _points([near, far]),
                "destinations": [poi],
            },
            DistanceProducerParams(accessibility_distance_m=150.0),
            dest,
        )
    )

    by_fid = {r.feature_id: r for r in rows}
    assert by_fid[far.id].value is None
    assert by_fid[far.id].quality_flag == "null"
    assert by_fid[far.id].lineage_json == {"reason": "beyond_max_distance"}
    assert by_fid[near.id].value == pytest.approx(100.0)
    assert by_fid[near.id].lineage_json["category"] == "convenience"


@pytest.mark.unit
def test_distance_kernel_emits_null_rows_when_no_destinations(tmp_path: Path) -> None:
    """No destinations of the category (e.g. a no-GTFS project for pt_stop) →
    one null row per sample point (downstream scorer reads it as no access)."""
    graph = _crs4326_line_graph([(0, 100.0), (100, 0.0)])
    sentinel = _network_sentinel(graph, tmp_path)
    sp = _feat("sample_point", sg.Point(0, 0))

    dest = next(d for d in ROUTED if d.key == "pt_gtfs_any")
    rows = _rows(
        _distance_kernel(
            {"network": [sentinel], "sample_points": _points([sp]), "destinations": []},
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

    rows = _rows(
        _density_kernel(
            {
                "network": [sentinel],
                "sample_points": _points([sp]),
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

    rows = _rows(
        _density_kernel(
            {
                "network": [sentinel],
                "sample_points": _points([sp]),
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
def test_an_unknown_population_never_changes_intersection_density(
    tmp_path: Path,
) -> None:
    """Intersection density is street geometry. A cell whose population is unknown
    still maps its nodes and keeps its junctions in the mean; only the population
    column skips it. Before, the node-to-cell map was built from populated cells
    only, so a WorldPop project and a GHSL project over the same streets reported
    different intersection densities (171 Las Palmas cells, up to 7.7%)."""
    import networkx as nx

    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:4326"
    for nid, x, y in [(0, 0, 0), (1, 100, 0), (2, -100, 0), (3, 0, 100), (4, 0, -100)]:
        graph.add_node(nid, x=x, y=y)
    for u, v in [(0, 1), (0, 2), (0, 3), (0, 4)]:
        graph.add_edge(u, v, length=100.0)
    sentinel = _network_sentinel(graph, tmp_path)
    west, east = uuid4(), uuid4()
    cells = [
        _grid_cell_feat(west, sg.box(-200, -200, -50, 200), area_km2=0.06),
        _grid_cell_feat(east, sg.box(-50, -200, 200, 200), area_km2=0.10),
    ]
    params = DensityProducerParams(
        density_buffer_m=200.0, intersection_count_tolerance_m=None
    )

    def run(pop: dict[Any, float], kind: str) -> Any:
        rows = _rows(
            _density_kernel(
                {
                    "network": [sentinel],
                    "sample_points": _points([_feat("sample_point", sg.Point(0, 0))]),
                    "grid_cells": cells,
                    "pop": pop,
                },
                params,
                kind,
            )
        )
        assert len(rows) == 1
        return rows[0].value

    both = {west: 600.0, east: 500.0}
    west_only = {west: 600.0}
    # The degree-4 junction (node 0) is in the east cell: (0/0.06 + 1/0.10) / 2.
    assert run(both, "intersection") == pytest.approx(5.0)
    assert run(west_only, "intersection") == run(both, "intersection")
    # Population: the unknown east cell is left out, not counted as empty.
    assert run(both, "population") == pytest.approx((600 / 0.06 + 500 / 0.10) / 2)
    assert run(west_only, "population") == pytest.approx(600 / 0.06)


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
        "sample_points": _points(sps),
        "grid_cells": [cell],
        "pop": {cell_id: 1000.0},
    }
    # Counts the shared buffer-Dijkstra passes (independent of the density value).
    params = DensityProducerParams(
        density_buffer_m=200.0,
        intersection_count_tolerance_m=None,
    )

    # Fresh memo + spies on both search entry points. The distinct snapped
    # nodes are collected up front and searched in ONE batched native call, so
    # the invariant is "one batch covering exactly the distinct nodes" rather
    # than "one single-source call per distinct node". The single-source spy
    # stays: it is the interpolation fallback, and it firing here would mean
    # the prefetch missed a node it should have enumerated.
    shared_artifacts = RunScopedArtifactCache()
    kernel_ctx = SimpleNamespace(shared_artifacts=shared_artifacts)
    batch_calls: list[list[int]] = []
    single_calls = {"n": 0}
    orig_batch = acc._densities_for_nodes
    orig_single = acc._reachable_nodes

    def _counting_batch(ctx: Any, nodes: Any, **k: Any) -> Any:
        batch_calls.append(list(nodes))
        return orig_batch(ctx, nodes, **k)

    def _counting_single(*a: Any, **k: Any) -> Any:
        single_calls["n"] += 1
        return orig_single(*a, **k)

    monkeypatch.setattr(acc, "_densities_for_nodes", _counting_batch)
    monkeypatch.setattr(acc, "_reachable_nodes", _counting_single)

    pop_rows = _rows(_density_kernel(inputs, params, "population", kernel_ctx))
    int_rows = _rows(_density_kernel(inputs, params, "intersection", kernel_ctx))

    # One pass total, shared by both producers: a single batched search over the
    # 2 distinct snapped nodes — NOT once per sample point (3) per producer
    # (which would be 6 searches).
    assert len(batch_calls) == 1
    assert len(batch_calls[0]) == 2
    assert len(set(batch_calls[0])) == 2, "batch was handed a duplicate node"
    assert single_calls["n"] == 0, "prefetch missed a node the kernel needed"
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
    start), all ON the ring, none at the centroid.

    The network here traces the ring itself, so the 30 m gate keeps every point and the
    count measures spacing alone."""
    from ghsci.indicators.builtins.accessibility import _filter_destinations

    square = sg.box(0.0, 0.0, 400.0, 400.0)
    spec = _spec(type_slug="open_space", predicate_kind="all", criterion="")

    pts = list(
        _filter_destinations(
            [_polygon_feat(square)],
            spec,
            "EPSG:3857",
            "EPSG:3857",
            edge_index=_edge_index_for(_ring_tables(square)),
        )
    )

    assert len(pts) == 81  # fractions 0, 20/1600, ..., 1.0 inclusive
    ring = square.exterior
    assert all(ring.distance(p) < 1e-6 for p in pts)
    centroid = square.centroid
    assert all(p.distance(centroid) > 100 for p in pts)


@pytest.mark.unit
def test_polygon_entry_points_are_gated_by_the_30m_network_proximity_rule() -> None:
    """The same square, but the only street is one 400 m edge along its southern side. Legacy
    (`_06`: `ST_DWithin(n.geom, l.geom, 30)`) keeps only the entry points near that street.

    Guarded at THIS level, not just at ``_points_near_network``: ``edge_index`` used to be an
    optional argument here, so a caller that forgot it silently got the ungated path — and
    every ungated park boundary point still snaps to *some* edge, which is how a park
    stranded across a ravine gets "reached"."""
    from ghsci.indicators.builtins.accessibility import _filter_destinations

    square = sg.box(0.0, 0.0, 400.0, 400.0)
    spec = _spec(type_slug="open_space", predicate_kind="all", criterion="")
    street = _line_tables([(0, 400.0), (400, 0.0)])  # y=0, spanning the south side

    pts = list(
        _filter_destinations(
            [_polygon_feat(square)],
            spec,
            "EPSG:3857",
            "EPSG:3857",
            edge_index=_edge_index_for(street),
        )
    )

    assert 0 < len(pts) < 81, (
        "the gate must drop the far side, not everything or nothing"
    )
    assert all(p.y <= 30.0 for p in pts), (
        "only points within 30 m of the street survive"
    )


@pytest.mark.unit
def test_small_polygon_destination_yields_single_entry_point() -> None:
    """Perimeter < spacing (legacy generate_series(0,1,step>1) = {0}) -> one
    entry point at the ring start."""
    from ghsci.indicators.builtins.accessibility import _filter_destinations

    tiny = sg.box(0.0, 0.0, 3.0, 3.0)  # 12 m perimeter
    spec = _spec(type_slug="open_space", predicate_kind="all", criterion="")

    pts = list(
        _filter_destinations(
            [_polygon_feat(tiny)],
            spec,
            "EPSG:3857",
            "EPSG:3857",
            edge_index=_edge_index_for(_ring_tables(tiny)),
        )
    )
    assert len(pts) == 1
    assert tiny.exterior.distance(pts[0]) < 1e-9


@pytest.mark.unit
def test_point_destinations_pass_through_unexpanded() -> None:
    """POIs/pt_stops are NOT gated — legacy snaps them unconditionally, no ``ST_DWithin``.
    ``_fake_feat`` is POINT(0 0) and the network here starts 1 km away, so a POI wrongly put
    behind the 30 m open-space gate would vanish."""
    from ghsci.indicators.builtins.accessibility import _filter_destinations

    spec = _spec(type_slug="poi", predicate_kind="all", criterion="")
    far_network = _line_tables([(1000, 100.0), (1100, 0.0)])

    pts = list(
        _filter_destinations(
            [_fake_feat(type_slug="poi", attrs={})],
            spec,
            "EPSG:3857",
            "EPSG:3857",
            edge_index=_edge_index_for(far_network),
        )
    )
    assert len(pts) == 1


# ---------------------------------------------------------------------
# The destination snap CHARGES the last leg (legacy / pgRouting model).
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_a_destination_off_the_network_charges_the_walk_along_the_street() -> None:
    """The whole point of the edge snap. A destination does not sit on a node — it sits
    beside a street, and you must WALK ALONG that street to its door.

    The old model snapped it to the nearest NODE for FREE (pandana's
    ``network.set_pois``), so once you stood at that node the destination cost nothing.
    That understated every distance by the last leg: a median of 23 m for a PT stop and
    52 m for a large park, which is the whole of the +1 % on the GTFS access scores and
    the +16.5 % on ``open_space_large``.

    Nodes at x = 0, 100, 200 on the x-axis. A destination at (150, 10) projects onto the
    100→200 edge at x=150 — 50 m from each endpoint. That 50 m is now charged."""
    tables = _line_tables([(0, 100.0), (100, 100.0), (200, 0.0)])
    rx_graph, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    edge_index = _build_edge_index_tables(tables, nid_to_idx)

    distances = _batch_nearest_distance(
        rx_graph=rx_graph,
        edge_index=edge_index,
        destinations=[sg.Point(150, 10)],
        max_distance_m=500,
    )
    osmnx_to_rx = {rx_graph[idx]["osmnx_id"]: idx for idx in rx_graph.node_indices()}

    # Both endpoints of the snapped edge pay the 50 m along-street walk...
    assert distances[osmnx_to_rx[2]] == pytest.approx(50.0)  # node at x=100
    assert distances[osmnx_to_rx[3]] == pytest.approx(50.0)  # node at x=200
    # ...and it propagates. Under the old zero-cost node snap this was 100.0, not 150.0.
    assert distances[osmnx_to_rx[1]] == pytest.approx(150.0)  # node at x=0

    # The perpendicular 10 m hop off the street is NOT charged (legacy records it as
    # `match_point_distance` and does not add it) — only the walk ALONG the street.
    assert distances[osmnx_to_rx[2]] == pytest.approx(50.0)


@pytest.mark.unit
def test_a_destination_on_a_node_still_costs_nothing() -> None:
    """The charge must be the along-edge walk, not a constant. A destination sitting
    exactly on a node projects to offset 0 there."""
    tables = _line_tables([(0, 100.0), (100, 100.0), (200, 0.0)])
    rx_graph, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    edge_index = _build_edge_index_tables(tables, nid_to_idx)

    distances = _batch_nearest_distance(
        rx_graph=rx_graph,
        edge_index=edge_index,
        destinations=[sg.Point(100, 0)],
        max_distance_m=500,
    )
    osmnx_to_rx = {rx_graph[idx]["osmnx_id"]: idx for idx in rx_graph.node_indices()}
    assert distances[osmnx_to_rx[2]] == pytest.approx(0.0)
    assert distances[osmnx_to_rx[1]] == pytest.approx(100.0)


@pytest.mark.unit
def test_polygon_entry_points_further_than_30m_from_a_street_are_dropped() -> None:
    """Legacy's open-space gate (`_06`: `ST_DWithin(n.geom, l.geom, 30)`, whence the
    `aos_public_*_nodes_30m_line` table names). A park boundary point stranded in a ravine
    is not an entrance — but ungated it still snaps to *some* edge and lets the park be
    "reached" from there."""
    from ghsci.indicators.builtins._accessibility_core import _points_near_network

    tables = _line_tables([(0, 100.0), (100, 100.0), (200, 0.0)])
    _rx, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    edge_index = _build_edge_index_tables(tables, nid_to_idx)

    kept = _points_near_network(
        edge_index,
        [sg.Point(100, 5), sg.Point(100, 29), sg.Point(100, 31), sg.Point(100, 500)],
        30.0,
    )
    assert [p.y for p in kept] == [5, 29]


@pytest.mark.unit
def test_a_reversed_edge_geometry_does_not_swap_the_two_offsets() -> None:
    """``_build_edge_index_tables`` orients each edge's geometry to its u→v endpoints, because a
    v→u LineString would swap n1/n2 and charge a destination the walk from the FAR endpoint.
    OSMnx normally emits u→v but does not guarantee it.

    Guarded because the branch is otherwise unreachable in this file: ``_line_tables`` adds
    no ``geometry`` at all, so the index synthesizes a forward u→v line every time and the
    swap never fires — a regression there would be invisible.

    Node 1 at x=0, node 2 at x=100, geometry written BACKWARDS as (100,0)→(0,0). A
    destination at (10, 5) projects 10 m from node 1 and 90 m from node 2."""
    tables = _tables(
        [(1, 0.0, 0.0), (2, 100.0, 0.0)],
        [(1, 2, 100.0, sg.LineString([(100, 0), (0, 0)]))],
    )
    rx_graph, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    edge_index = _build_edge_index_tables(tables, nid_to_idx)

    distances = _batch_nearest_distance(
        rx_graph=rx_graph,
        edge_index=edge_index,
        destinations=[sg.Point(10, 5)],
        max_distance_m=500,
    )
    osmnx_to_rx = {rx_graph[idx]["osmnx_id"]: idx for idx in rx_graph.node_indices()}

    # Un-oriented, these two come out swapped: 90 at node 1 and 10 at node 2.
    assert distances[osmnx_to_rx[1]] == pytest.approx(10.0)
    assert distances[osmnx_to_rx[2]] == pytest.approx(90.0)


@pytest.mark.unit
def test_a_multilinestring_edge_geometry_falls_back_to_the_straight_line() -> None:
    """``geom.coords`` raises ``NotImplementedError`` on a multi-part geometry, so the
    orientation step would crash the whole indicator run. ``_network_io`` already documents
    that osmnx's ``consolidate_intersections`` can emit MultiLineString and guards its WRITE
    path; the read path must not die on the shape its own writer tolerates.

    Unreachable today (NetworkLoader never runs ``rebuild_graph=True``, and the real Las
    Palmas artifact is 62,554/62,554 LineString) — which is exactly why it needs a test."""
    tables = _tables(
        [(1, 0.0, 0.0), (2, 100.0, 0.0)],
        [
            (
                1,
                2,
                100.0,
                sg.MultiLineString([[(0, 0), (50, 0)], [(50, 0), (100, 0)]]),
            )
        ],
    )
    rx_graph, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    edge_index = _build_edge_index_tables(tables, nid_to_idx)  # must not raise

    distances = _batch_nearest_distance(
        rx_graph=rx_graph,
        edge_index=edge_index,
        destinations=[sg.Point(25, 5)],
        max_distance_m=500,
    )
    osmnx_to_rx = {rx_graph[idx]["osmnx_id"]: idx for idx in rx_graph.node_indices()}
    assert distances[osmnx_to_rx[1]] == pytest.approx(25.0)
    assert distances[osmnx_to_rx[2]] == pytest.approx(75.0)


# ---------------------------------------------------------------------
# Shared routing preparation (run-scoped memo).
# ---------------------------------------------------------------------


@pytest.mark.unit
def test_prepare_routing_shares_prep_and_the_read_only_graph(
    tmp_path: Path,
) -> None:
    """Two producers over the same network + sample set reuse one KDTree /
    snap / endpoint prep and one routing graph. Sharing the graph is safe
    because nothing mutates it: the destination search appends its
    super-source to a CSR copy, and the CSR itself is cached on the graph.

    The ``edge_index`` assertion is load-bearing and easy to read past. About
    ten accessibility producers share one compute run, and an STRtree over a
    city's ~62k edges costs ~0.35 s to build: rebuilding it per producer put
    3.5 s of pure waste into a 56 s indicator run. This is the only place that
    reuse is checked — the graph-shaped builder used to memoize on the graph
    object itself and had its own test, but the tables builder is a pure
    function and the memo now lives here, in the run-scoped prep cache. Losing
    it re-introduces a silent 6 % regression no correctness test would catch.

    That relocation narrows the reuse: the old memo sat on the graph object, so
    any two calls holding the same graph shared an index, while this one is
    scoped to a run. It costs nothing in production, where every producer of a
    compute run resolves through one orchestrator-owned ``RunScopedArtifactCache``
    — a producer invoked standalone with ``shared_artifacts=None`` rebuilds, and
    that is the direct-use and test path, not the shipped one."""
    from ghsci.indicators.builtins.accessibility import _prepare_routing

    graph = _crs4326_line_graph([(0, 100.0), (100, 100.0), (200, 0.0)])
    sentinel = _network_sentinel(graph, tmp_path)
    sp = _feat(
        "sample_point",
        sg.Point(50, 0),
        attrs={"n1": "1", "n2": "2", "n1_distance": 50.0, "n2_distance": 50.0},
    )
    inputs = {"network": [sentinel], "sample_points": _points([sp])}

    shared_artifacts = RunScopedArtifactCache()
    first = _prepare_routing(inputs, shared_artifacts)
    second = _prepare_routing(inputs, shared_artifacts)
    assert first is not None and second is not None

    # Shared, immutable prep — one build served both.
    assert first.kdtree is second.kdtree
    assert first.edge_index is second.edge_index
    assert first.sp_endpoints is second.sp_endpoints
    assert first.sp_node_ids == second.sp_node_ids
    # One read-only routing graph, so one cached CSR for every producer.
    assert first.rx_graph is second.rx_graph


@pytest.mark.unit
def test_prepare_routing_rebuilds_for_a_different_sample_set(
    tmp_path: Path,
) -> None:
    """The memo key includes the sample-point lineage: a different resolved
    sample set (e.g. a scenario overlay) must never be served another set's
    snap assignments."""
    from ghsci.indicators.builtins.accessibility import _prepare_routing

    graph = _crs4326_line_graph([(0, 100.0), (100, 100.0), (200, 0.0)])
    sentinel = _network_sentinel(graph, tmp_path)
    sp_a = _feat("sample_point", sg.Point(0, 0))
    sp_b = _feat("sample_point", sg.Point(200, 0))

    shared_artifacts = RunScopedArtifactCache()
    # Held for the whole test, as the resolver holds a phase's inputs: the prep
    # is keyed by the input's identity, which a freed object hands on.
    points_a, points_b = _points([sp_a]), _points([sp_b])
    prep_a = _prepare_routing(
        {"network": [sentinel], "sample_points": points_a}, shared_artifacts
    )
    prep_b = _prepare_routing(
        {"network": [sentinel], "sample_points": points_b}, shared_artifacts
    )
    assert prep_a is not None and prep_b is not None
    assert [sid for sid, _ in prep_a.sp_node_ids] == [sp_a.id]
    assert [sid for sid, _ in prep_b.sp_node_ids] == [sp_b.id]


def test_density_reduction_is_exactly_rounded() -> None:
    """The density mean must reduce with correctly-rounded summation.

    ``unique_cell_mean`` is a mean over a *set* of cells, so the summation order
    is an implementation detail — but only an exactly-rounded sum makes the
    result independent of it. CPython's ``sum`` (Neumaier since 3.12) and
    ``math.fsum`` agree; numpy's pairwise ``mean`` does not, and swapping the
    reduction for it would silently move every published density value while
    looking like a pure refactor.

    This pins the property the ``max_abs_diff == 0.0`` parity gate depends on.
    """
    import numpy as np

    rng = np.random.default_rng(20260816)
    for _ in range(200):
        size = int(rng.integers(2, 400))
        # A realistic per-cell density spread: many near-empty cells alongside
        # dense ones is exactly where naive summation drifts.
        values = np.concatenate(
            [rng.random(size // 2) * 50.0, rng.random(size - size // 2) * 45_000.0]
        )
        shuffled = values[rng.permutation(size)]
        assert math.fsum(values.tolist()) == math.fsum(shuffled.tolist()), (
            "fsum must not depend on summation order"
        )
        assert sum(values.tolist()) == math.fsum(values.tolist()), (
            "the fallback's sum() and the search's fsum() must agree"
        )


def test_density_mean_is_fsum_end_to_end(tmp_path: Path) -> None:
    """The published density is ``math.fsum(cell densities) / cell count``.

    Sized to actually bite: a star graph whose centre reaches 301 cells over
    unit-length edges, with densities spanning near-zero to tens of thousands.
    That is where pairwise summation drifts from correctly-rounded — the
    fixture's pairwise mean differs from the fsum mean, so swapping the
    reduction for ``np.mean``/``np.add.reduce`` fails this test, and on the
    real Turin project the same swap moves published values by ~1.1e-11.
    A handful of cells would not detect it.
    """
    import networkx as nx
    import numpy as np

    leaves = 300
    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:4326"
    graph.add_node(0, x=0.0, y=0.0)
    for i in range(1, leaves + 1):
        graph.add_node(i, x=float(i * 100), y=0.0)
        # Unit-length edges: every leaf is one metre away over the network, so
        # the buffer reaches all of them regardless of how far apart they plot.
        graph.add_edge(0, i, length=1.0)
    sentinel = _network_sentinel(graph, tmp_path)

    cells, pop = [], {}
    for i in range(leaves + 1):
        cell_id = uuid4()
        centre = float(i * 100)
        cells.append(
            _grid_cell_feat(
                cell_id,
                sg.box(centre - 40, -40, centre + 40, 40),
                area_km2=0.0064,
            )
        )
        # Mixed magnitudes: half near-empty, half dense.
        pop[cell_id] = 0.31 if i % 2 else 1.0 + i * 293.7
    inputs = {
        "network": [sentinel],
        "sample_points": _points([_feat("sample_point", sg.Point(0, 0))]),
        "grid_cells": cells,
        "pop": pop,
    }
    params = DensityProducerParams(
        density_buffer_m=200.0, intersection_count_tolerance_m=None
    )

    rows = _rows(
        _density_kernel(
            inputs,
            params,
            "population",
            SimpleNamespace(shared_artifacts=RunScopedArtifactCache()),
        )
    )

    densities = [value / 0.0064 for value in pop.values()]
    expected = math.fsum(densities) / len(densities)
    assert [row.value for row in rows] == [expected]
    assert float(np.mean(densities)) != expected, "fixture too tame to bite"


@pytest.mark.unit
def test_access_scores_unset_seeds_nothing() -> None:
    """``access_scores.scoring=None`` means "no preference": zero entries, so
    existing projects fingerprint identically and nothing recomputes."""
    from ghsci.indicators.config import indicator_params_by_slug
    from ghsci.testing import make_project_config

    by_slug = indicator_params_by_slug(
        make_project_config(),
        ["sp_access_convenience_score", "pct_access_500m_convenience_score"],
    )
    assert by_slug == {}


@pytest.mark.unit
def test_access_scores_scoring_seeds_both_families() -> None:
    """One project-level decision lands on the sample-point AND grid access
    params (the two surfaces that could silently diverge), and only there."""
    from ghsci.indicators.config import indicator_params_by_slug
    from ghsci.settings.accessibility import AccessScoresConfig
    from ghsci.testing import make_project_config

    cfg = make_project_config(
        access_scores=AccessScoresConfig(scoring="soft_threshold", slope=3.0)
    )
    slugs = [
        "sp_access_convenience_score",
        "pct_access_500m_convenience_score",
        "sp_distance_convenience_m",  # no scoring field → not seeded
        "population_per_sqkm",  # no parameters model → not seeded
    ]
    by_slug = indicator_params_by_slug(cfg, slugs)
    assert set(by_slug) == {
        "sp_access_convenience_score",
        "pct_access_500m_convenience_score",
    }
    for slug in by_slug:
        assert by_slug[slug]["scoring"] == "soft_threshold", slug
        assert by_slug[slug]["slope"] == 3.0, slug
    # Grid params keep their own routing default alongside the seed.
    assert (
        by_slug["pct_access_500m_convenience_score"]["accessibility_distance_m"]
        == 1500.0
    )


@pytest.mark.unit
def test_indicator_override_wins_over_access_scores_seed() -> None:
    from ghsci.indicators.config import indicator_params_by_slug
    from ghsci.settings import IndicatorSettings
    from ghsci.settings.accessibility import AccessScoresConfig
    from ghsci.testing import make_project_config

    cfg = make_project_config(
        access_scores=AccessScoresConfig(scoring="soft_threshold"),
        indicators=IndicatorSettings(
            overrides={"sp_access_convenience_score": {"scoring": "binary"}}
        ),
    )
    by_slug = indicator_params_by_slug(
        cfg,
        ["sp_access_convenience_score", "pct_access_500m_convenience_score"],
    )
    assert by_slug["sp_access_convenience_score"]["scoring"] == "binary"
    assert by_slug["pct_access_500m_convenience_score"]["scoring"] == "soft_threshold"


# ---- directed-profile guard at both routing-prep chokepoints ----


def test_routing_structures_reject_directed_sentinel() -> None:
    from ghsci.indicators.builtins.accessibility import (
        _routing_structures,
        shared_network_routing,
    )

    directed = SimpleNamespace(
        attributes_json={"profile": "cycling", "profile_bidirectional": False}
    )
    with pytest.raises(ValueError, match="DIRECTED profile"):
        _routing_structures(directed)
    with pytest.raises(ValueError, match="DIRECTED profile"):
        shared_network_routing(directed, network=None)
