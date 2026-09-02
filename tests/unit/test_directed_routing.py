"""The directed routing engine: one-way arcs survive graph construction, a
destination-seeded search answers origin→destination, and a MID-EDGE snap
cannot travel against the arrow.

The engine is built here but stays unreachable in production: the profile
guard (``require_bidirectional_profile``) still rejects directed profiles
until the validation harness certifies them.
"""

from __future__ import annotations

import math
from types import SimpleNamespace

import pandas as pd
import pytest
from shapely.geometry import LineString, Point

from ghsci.indicators.builtins._accessibility_core import (
    _batch_nearest_distance,
    _build_edge_index_tables,
    _build_rx_network_tables,
    _edge_traversal,
    _reverse_graph,
    _snap_points_to_edges,
    connect_points_to_network,
    distance_from_network_location,
    is_directed_graph,
)

pytestmark = pytest.mark.unit


def _tables(edges: list[tuple[int, int]], xy: dict[int, tuple[float, float]]):
    """Canonical network_v1 tables: one ROW PER ARC, which is how the
    canonical layer encodes direction (two-way = two rows, one-way = one)."""
    nodes = pd.DataFrame(
        {
            "osmid": list(xy),
            "x": [p[0] for p in xy.values()],
            "y": [p[1] for p in xy.values()],
        }
    )
    rows = []
    for u, v in edges:
        rows.append(
            {
                "u": u,
                "v": v,
                "key": 0,
                "length": math.dist(xy[u], xy[v]),
                "geometry": LineString([xy[u], xy[v]]),
            }
        )
    return SimpleNamespace(nodes=nodes, edges=pd.DataFrame(rows))


# A—B one-way (A→B only), B—C two-way.
_XY = {1: (0.0, 0.0), 2: (100.0, 0.0), 3: (200.0, 0.0)}
_ARCS = [(1, 2), (2, 3), (3, 2)]


def test_a_directed_profile_keeps_its_arcs() -> None:
    tables = _tables(_ARCS, _XY)
    directed, _kd, nid = _build_rx_network_tables(tables, bidirectional=False)
    assert is_directed_graph(directed)
    assert directed.has_edge(nid[1], nid[2])
    assert not directed.has_edge(nid[2], nid[1])  # the one-way stays one-way
    assert directed.has_edge(nid[2], nid[3])
    assert directed.has_edge(nid[3], nid[2])

    symmetric, _kd2, nid2 = _build_rx_network_tables(tables, bidirectional=True)
    assert not is_directed_graph(symmetric)
    # The pedestrian fold is unchanged: the same pair, once, both ways usable.
    assert symmetric.has_edge(nid2[1], nid2[2])
    assert symmetric.num_edges() == 2


def test_the_transpose_reverses_every_arc() -> None:
    tables = _tables(_ARCS, _XY)
    directed, _kd, nid = _build_rx_network_tables(tables, bidirectional=False)
    reverse = _reverse_graph(directed)
    assert reverse.has_edge(nid[2], nid[1])
    assert not reverse.has_edge(nid[1], nid[2])
    assert reverse.num_nodes() == directed.num_nodes()


def test_the_edge_index_groups_a_two_way_street_and_flags_a_one_way() -> None:
    tables = _tables(_ARCS, _XY)
    _g, _kd, nid = _build_rx_network_tables(tables, bidirectional=False)
    index = _build_edge_index_tables(tables, nid, bidirectional=False)

    # Three arcs, two geometries: the two-way street is ONE entry, or the
    # STRtree could snap a destination to whichever arc it happened to pick.
    assert len(index.geoms) == 2
    flags = {}
    for i, (n1, n2) in enumerate(index.endpoints):
        flags[frozenset((n1, n2))] = _edge_traversal(index, i)
    assert flags[frozenset((nid[1], nid[2]))] == (True, False)  # one-way
    assert flags[frozenset((nid[2], nid[3]))] == (True, True)  # two-way


def test_a_pedestrian_index_stays_legal_in_both_directions() -> None:
    tables = _tables(_ARCS, _XY)
    _g, _kd, nid = _build_rx_network_tables(tables, bidirectional=True)
    index = _build_edge_index_tables(tables, nid, bidirectional=True)
    assert all(
        _edge_traversal(index, i) == (True, True) for i in range(len(index.geoms))
    )


def test_distance_is_origin_to_destination_not_the_reverse() -> None:
    """The three-node line 1 →(one-way)→ 2 ↔ 3, with a destination AT node 1.

    Node 3 cannot reach node 1 (it would have to go against the one-way), so
    its distance must be unreachable — while a search that forgot to transpose
    would happily report 200 m, which is the distance FROM the destination.
    """
    tables = _tables(_ARCS, _XY)
    graph, _kd, nid = _build_rx_network_tables(tables, bidirectional=False)
    index = _build_edge_index_tables(tables, nid, bidirectional=False)

    distances = _batch_nearest_distance(
        rx_graph=graph,
        edge_index=index,
        destinations=[Point(0.0, 0.0)],  # at node 1
        max_distance_m=1000.0,
    )
    assert nid[1] in distances  # the destination's own node
    assert nid[2] not in distances and nid[3] not in distances

    # Mirror image: a destination at node 3 IS reachable from 1 and 2.
    reachable = _batch_nearest_distance(
        rx_graph=graph,
        edge_index=index,
        destinations=[Point(200.0, 0.0)],
        max_distance_m=1000.0,
    )
    assert reachable[nid[1]] == pytest.approx(200.0)
    assert reachable[nid[2]] == pytest.approx(100.0)


def test_a_mid_edge_destination_cannot_be_reached_against_the_arrow() -> None:
    """A destination halfway down the one-way 1→2. Reaching it means entering
    at 1 and travelling 50 m; arriving from 2 would drive the wrong way up the
    street, so node 2 must not be seeded — the error a both-endpoints seed
    hides is bounded by the edge, and an edge can be hundreds of metres."""
    tables = _tables(_ARCS, _XY)
    _g, _kd, nid = _build_rx_network_tables(tables, bidirectional=False)
    index = _build_edge_index_tables(tables, nid, bidirectional=False)

    (snap,) = _snap_points_to_edges(index, [Point(50.0, 0.0)])
    assert snap is not None
    legs = {snap.n1_idx: snap.n1_distance, snap.n2_idx: snap.n2_distance}
    assert legs[nid[1]] == pytest.approx(50.0)  # legal approach
    assert math.isinf(legs[nid[2]])  # illegal: against the one-way


def test_a_mid_edge_origin_may_only_leave_the_legal_way() -> None:
    tables = _tables(_ARCS, _XY)
    _g, _kd, nid = _build_rx_network_tables(tables, bidirectional=False)
    index = _build_edge_index_tables(tables, nid, bidirectional=False)

    (location,) = connect_points_to_network(index, [Point(50.0, 5.0)])
    legs = {
        location.n1_idx: location.n1_distance,
        location.n2_idx: location.n2_distance,
    }
    # Leaving toward node 2 is with the arrow; toward node 1 is against it.
    assert legs[nid[2]] == pytest.approx(50.0)
    assert math.isinf(legs[nid[1]])
    # And the illegal leg never contributes a distance, even when its node is
    # otherwise close to a destination.
    assert distance_from_network_location(
        location, {nid[1]: 0.0, nid[2]: 10.0}
    ) == pytest.approx(5.0 + 10.0 + 50.0)


def test_a_two_way_street_keeps_both_legs() -> None:
    tables = _tables(_ARCS, _XY)
    _g, _kd, nid = _build_rx_network_tables(tables, bidirectional=False)
    index = _build_edge_index_tables(tables, nid, bidirectional=False)

    (snap,) = _snap_points_to_edges(index, [Point(150.0, 0.0)])  # on 2↔3
    assert snap is not None
    assert not math.isinf(snap.n1_distance)
    assert not math.isinf(snap.n2_distance)


def test_the_symmetric_engine_is_untouched_by_any_of_this() -> None:
    """The pedestrian path: undirected graph, per-row index, both legs live —
    the same numbers as before the directed engine existed."""
    tables = _tables(_ARCS, _XY)
    graph, _kd, nid = _build_rx_network_tables(tables)
    index = _build_edge_index_tables(tables, nid)

    distances = _batch_nearest_distance(
        rx_graph=graph,
        edge_index=index,
        destinations=[Point(0.0, 0.0)],
        max_distance_m=1000.0,
    )
    # Everything reaches everything on a walkable line.
    assert distances[nid[2]] == pytest.approx(100.0)
    assert distances[nid[3]] == pytest.approx(200.0)


def test_directed_csr_is_not_mirrored_and_transposes_on_request() -> None:
    from ghsci.indicators.builtins._accessibility_core import _reach_csr_arrays

    tables = _tables(_ARCS, _XY)
    graph, _kd, nid = _build_rx_network_tables(tables, bidirectional=False)

    forward = _reach_csr_arrays(graph)
    reverse = _reach_csr_arrays(graph, reverse=True)
    assert forward is not None and reverse is not None
    # Three arcs in, three entries out — no mirroring.
    assert forward[1].size == 3
    # Node 1 has an out-arc forward, none on the transpose.
    assert forward[0][nid[1] + 1] - forward[0][nid[1]] == 1
    assert reverse[0][nid[1] + 1] - reverse[0][nid[1]] == 0
