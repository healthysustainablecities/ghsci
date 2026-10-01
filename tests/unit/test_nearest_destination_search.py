"""The nearest-destination search: scipy's Dijkstra on the routing CSR must
reproduce the rustworkx super-source search it replaced, value for value, the
batched destination snap must reproduce the per-destination loop, and one
destination category is routed once per run for every producer that reads it."""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
import shapely
from shapely.geometry import LineString, Point

import ghsci.indicators.builtins.accessibility as accessibility
from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators.builtins._accessibility_config import DESTINATION_CATEGORIES
from ghsci.indicators.builtins._accessibility_core import (
    _batch_nearest_distance,
    _bounded_dijkstra_distances,
    _build_edge_index_tables,
    _build_rx_network_tables,
    _DestSnap,
    _edge_scale,
    _edge_traversal,
    _EdgeIndex,
    _snap_points_to_edges,
    is_directed_graph,
)
from ghsci.indicators.methodology import resolve_methodology

pytestmark = pytest.mark.unit


def _random_network(seed: int) -> SimpleNamespace:
    """Canonical tables, one row per arc: a jittered lattice with two-way
    streets, one-way arcs, parallel arcs of different lengths, bent geometries
    and zero-length rows."""
    rng = np.random.default_rng(seed)
    side = 14
    xy = {
        i * side + j: (j * 80.0 + rng.normal(0, 9), i * 80.0 + rng.normal(0, 9))
        for i in range(side)
        for j in range(side)
    }
    rows = []
    for i in range(side):
        for j in range(side):
            here = i * side + j
            for there in (
                here + 1 if j + 1 < side else None,
                here + side if i + 1 < side else None,
            ):
                if there is None or rng.random() < 0.08:
                    continue
                (x0, y0), (x1, y1) = xy[here], xy[there]
                bend = (
                    0.5 * (x0 + x1) + rng.normal(0, 6),
                    0.5 * (y0 + y1) + rng.normal(0, 6),
                )
                line = LineString([xy[here], bend, xy[there]])
                length = float(line.length) * float(rng.uniform(0.98, 1.04))
                if rng.random() < 0.03:
                    length = 0.0
                arcs = (
                    [(here, there)]
                    if rng.random() < 0.2
                    else [(here, there), (there, here)]
                )
                if rng.random() < 0.05:
                    arcs.append((here, there))  # a parallel, longer arc
                for k, (u, v) in enumerate(arcs):
                    geometry = line if u == here else LineString(line.coords[::-1])
                    rows.append(
                        {
                            "u": u,
                            "v": v,
                            "key": k,
                            "length": length * (1 + 0.3 * k),
                            "geometry": geometry,
                        }
                    )
    nodes = pd.DataFrame(
        {
            "osmid": list(xy),
            "x": [p[0] for p in xy.values()],
            "y": [p[1] for p in xy.values()],
        }
    )
    return SimpleNamespace(nodes=nodes, edges=pd.DataFrame(rows))


def _rustworkx_super_source_search(
    rx_graph: Any,
    edge_index: _EdgeIndex,
    destinations: list[Any],
    max_distance_m: float,
    policy: Any,
) -> dict[int, float]:
    """The search this module replaced, kept as the oracle: a virtual
    super-source added to (a copy of, or the transpose of) the rustworkx graph
    and a Python-visitor bounded Dijkstra from it."""
    import rustworkx as rx

    snaps = [
        snap
        for snap in _snap_points_to_edges(edge_index, destinations, policy)
        if snap is not None
    ]
    if not snaps:
        return {}
    seeds: dict[int, float] = {}
    for snap in snaps:
        for node, offset in (
            (snap.n1_idx, snap.n1_distance),
            (snap.n2_idx, snap.n2_distance),
        ):
            if not math.isinf(offset) and (node not in seeds or offset < seeds[node]):
                seeds[node] = offset
    if is_directed_graph(rx_graph):
        search = rx.PyDiGraph(multigraph=False)
        search.add_nodes_from([None] * rx_graph.num_nodes())
        search.add_edges_from([(v, u, w) for u, v, w in rx_graph.weighted_edge_list()])
    else:
        search = rx.PyGraph(multigraph=False)
        search.add_nodes_from([None] * rx_graph.num_nodes())
        search.add_edges_from(list(rx_graph.weighted_edge_list()))
    source = search.add_node(None)
    for node, offset in seeds.items():
        search.add_edge(source, node, offset)
    distances = _bounded_dijkstra_distances(search, [source], max_distance_m)
    distances.pop(source, None)
    return distances


@pytest.mark.parametrize("bidirectional", [True, False], ids=["symmetric", "directed"])
@pytest.mark.parametrize("policy_name", [None, "legacy_v0", "v1"])
def test_scipy_search_matches_the_rustworkx_super_source_search(
    bidirectional: bool, policy_name: str | None
) -> None:
    """Same reached set, same distances, bit for bit — including a radius set
    exactly to a reached distance, where an exclusive bound would drop it."""
    policy = None if policy_name is None else resolve_methodology(policy_name)
    tables = _random_network(seed=11)
    graph, _kdtree, nid = _build_rx_network_tables(tables, bidirectional=bidirectional)
    index = _build_edge_index_tables(tables, nid, bidirectional=bidirectional)
    rng = np.random.default_rng(5)
    destinations = [Point(xy) for xy in rng.uniform(-40, 1080, size=(25, 2))]
    destinations += [Point(tables.nodes.x[3], tables.nodes.y[3])]  # exactly on a node

    wide = _rustworkx_super_source_search(graph, index, destinations, 5_000.0, policy)
    boundary = sorted(wide.values())[len(wide) // 3]
    for radius in (5_000.0, 400.0, boundary):
        expected = _rustworkx_super_source_search(
            graph, index, destinations, radius, policy
        )
        actual = _batch_nearest_distance(
            rx_graph=graph,
            edge_index=index,
            destinations=destinations,
            max_distance_m=radius,
            policy=policy,
        )
        assert actual == expected, radius
    assert any(value == boundary for value in actual.values())


def _snap_one_destination_at_a_time(
    index: _EdgeIndex, points: list[Any], policy: Any
) -> list[Any]:
    """The per-destination loop ``_snap_points_to_edges`` replaced (oracle)."""
    charge = bool(policy is not None and policy.connector_charging)
    scale_units = bool(policy is not None and policy.offset_unit_scaling)
    cap = policy.max_snap_m if policy is not None else None
    out: list[Any] = []
    for point, position in zip(
        points, np.atleast_1d(index.tree.nearest(points)), strict=True
    ):
        i = int(position)
        geometry = index.geoms[i]
        n1, n2 = index.endpoints[i]
        along = max(0.0, float(geometry.project(point)))
        n1_off, n2_off = along, max(0.0, index.lengths[i] - along)
        connector = (
            float(point.distance(geometry.interpolate(along)))
            if charge or cap is not None
            else 0.0
        )
        if cap is not None and connector > cap:
            out.append(None)
            continue
        if scale_units:
            n1_off *= _edge_scale(index, i)
            n2_off *= _edge_scale(index, i)
        if charge:
            n1_off += connector
            n2_off += connector
        forward_ok, backward_ok = _edge_traversal(index, i)
        out.append(
            _DestSnap(
                n1,
                n2,
                n1_off if forward_ok else math.inf,
                n2_off if backward_ok else math.inf,
            )
        )
    return out


@pytest.mark.parametrize("bidirectional", [True, False], ids=["symmetric", "directed"])
@pytest.mark.parametrize("policy_name", [None, "legacy_v0", "v1"])
def test_batched_destination_snap_matches_the_per_destination_loop(
    bidirectional: bool, policy_name: str | None
) -> None:
    policy = None if policy_name is None else resolve_methodology(policy_name)
    tables = _random_network(seed=3)
    _graph, _kdtree, nid = _build_rx_network_tables(tables, bidirectional=bidirectional)
    index = _build_edge_index_tables(tables, nid, bidirectional=bidirectional)
    rng = np.random.default_rng(8)
    points = [
        Point(xy) for xy in rng.uniform(-900, 2_000, size=(1_500, 2))
    ]  # some beyond the v1 cap
    points += [Point(c) for g in index.geoms[:40] for c in g.coords]

    assert _snap_points_to_edges(
        index, points, policy
    ) == _snap_one_destination_at_a_time(index, points, policy)


def test_one_search_per_category_serves_every_producer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The grid producer and the sample-point producer of a category read the
    same field; a second category gets its own."""
    tables = _random_network(seed=1)
    graph, _kdtree, nid = _build_rx_network_tables(tables)
    index = _build_edge_index_tables(tables, nid)
    rows = [
        SimpleNamespace(
            type_slug="poi",
            geometry_wkb_hex=shapely.to_wkb(Point(x, y), hex=True),
            attributes_json={"category_id": category},
        )
        for x, y, category in [
            (100, 100, "convenience"),
            (900, 700, "fresh_food_market"),
        ]
    ]
    searches: list[int] = []
    real_search = accessibility.nearest_destination_distances

    def counting_search(**kwargs: Any) -> Any:
        searches.append(1)
        return real_search(**kwargs)

    monkeypatch.setattr(accessibility, "nearest_destination_distances", counting_search)
    monkeypatch.setattr(accessibility, "_reproject", lambda geometry, **_kw: geometry)
    cache = RunScopedArtifactCache()
    convenience, fresh = (
        next(d for d in DESTINATION_CATEGORIES if d.criterion == criterion)
        for criterion in ("convenience", "fresh_food_market")
    )

    def field(destination: Any) -> Any:
        return accessibility.nearest_destination_field(
            network_key="net",
            rx_graph=graph,
            edge_index=index,
            network_crs="EPSG:3857",
            destination_rows=rows,
            destination=destination,
            max_distance_m=1_500.0,
            policy=resolve_methodology("legacy_v0"),
            shared_artifacts=cache,
        )

    grid_side, sample_side = field(convenience), field(convenience)
    assert grid_side is sample_side and len(searches) == 1
    assert grid_side.found and grid_side.node_distances()
    assert not grid_side.distances.flags.writeable  # shared, so read-only

    field(fresh)
    assert len(searches) == 2
