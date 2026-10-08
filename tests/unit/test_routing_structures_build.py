"""The routing-structure builders read the network tables with array
operations; they must build exactly what the row-by-row loops they replaced
built, down to edge order, float weights and the edge index's orientation.

The loops are kept below, verbatim, as the oracle."""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
import shapely
from shapely.geometry import LineString, MultiLineString

from ghsci.indicators.builtins._accessibility_core import (
    _build_edge_index_tables,
    _build_rx_network_tables,
    _EdgeIndex,
)

pytestmark = pytest.mark.unit


def _unit_scale(routing_length: float, planar_length: float) -> float:
    """``routing_length / planar_length`` with the degenerate cases pinned to
    1.0: a zero/missing routing length (loop or synthetic edge) or a zero
    planar length has no meaningful ratio, and 1.0 keeps that edge's offsets
    in their planar metric rather than blowing them up or zeroing them."""
    if routing_length > 0.0 and planar_length > 0.0:
        return routing_length / planar_length
    return 1.0


def _rx_tables_loop(
    tables: Any, *, bidirectional: bool = True
) -> tuple[Any, Any, dict[Any, int]]:
    import rustworkx as rx
    from scipy.spatial import KDTree

    rx_graph = (
        rx.PyGraph(multigraph=False)
        if bidirectional
        else rx.PyDiGraph(multigraph=False)
    )
    nid_to_idx: dict[Any, int] = {}
    coords: list[tuple[float, float]] = []
    node_xy: dict[Any, tuple[float, float]] = {}
    for row in tables.nodes.itertuples(index=False):
        xy = (float(row.x), float(row.y))
        idx = rx_graph.add_node({"osmnx_id": row.osmid})
        nid_to_idx[row.osmid] = idx
        node_xy[row.osmid] = xy
        coords.append(xy)
    edge_min_len: dict[tuple[int, int], float] = {}
    for row in tables.edges.itertuples(index=False):
        ui = nid_to_idx.get(row.u)
        vi = nid_to_idx.get(row.v)
        if ui is None or vi is None or ui == vi:
            continue
        key = (min(ui, vi), max(ui, vi)) if bidirectional else (ui, vi)
        length = float(row.length or 0.0)
        if length == 0.0:
            u_xy = node_xy[row.u]
            v_xy = node_xy[row.v]
            length = math.hypot(u_xy[0] - v_xy[0], u_xy[1] - v_xy[1])
        current = edge_min_len.get(key)
        if current is None or length < current:
            edge_min_len[key] = length
    for (a, b), length in edge_min_len.items():
        rx_graph.add_edge(a, b, length)
    coords_arr = np.asarray(coords, dtype=float).reshape(-1, 2)
    return rx_graph, (KDTree(coords_arr) if len(coords_arr) > 0 else None), nid_to_idx


def _edge_index_loop(
    tables: Any, nid_to_idx: dict[Any, int], *, bidirectional: bool = True
) -> _EdgeIndex:
    node_xy = {
        row.osmid: (float(row.x), float(row.y))
        for row in tables.nodes.itertuples(index=False)
    }
    geoms: list[Any] = []
    endpoints: list[tuple[int, int]] = []
    lengths: list[float] = []
    scales: list[float] = []
    forward_ok: list[bool] = []
    backward_ok: list[bool] = []
    pair_position: dict[tuple[int, int], int] = {}
    for row in tables.edges.itertuples(index=False):
        ui = nid_to_idx.get(row.u)
        vi = nid_to_idx.get(row.v)
        u_xy = node_xy.get(row.u)
        v_xy = node_xy.get(row.v)
        if ui is None or vi is None or ui == vi or u_xy is None or v_xy is None:
            continue
        geom = row.geometry
        if geom is None or geom.geom_type != "LineString" or geom.length == 0:
            geom = LineString([u_xy, v_xy])
        first = geom.coords[0]
        if math.dist(first, u_xy) > math.dist(first, v_xy):
            ui, vi = vi, ui
        if bidirectional:
            geoms.append(geom)
            endpoints.append((ui, vi))
            lengths.append(float(geom.length))
            scales.append(_unit_scale(float(row.length or 0.0), float(geom.length)))
            continue
        key = (min(ui, vi), max(ui, vi))
        arc_tail = nid_to_idx.get(row.u)
        position = pair_position.get(key)
        if position is None:
            pair_position[key] = len(geoms)
            geoms.append(geom)
            endpoints.append((ui, vi))
            lengths.append(float(geom.length))
            scales.append(_unit_scale(float(row.length or 0.0), float(geom.length)))
            forward_ok.append(arc_tail == ui)
            backward_ok.append(arc_tail != ui)
            continue
        stored_n1, _stored_n2 = endpoints[position]
        if arc_tail == stored_n1:
            forward_ok[position] = True
        else:
            backward_ok[position] = True
    return _EdgeIndex(
        tree=shapely.STRtree(geoms) if geoms else None,
        geoms=geoms,
        endpoints=endpoints,
        lengths=lengths,
        scales=scales,
        forward_ok=forward_ok,
        backward_ok=backward_ok,
    )


def _adversarial_tables(seed: int) -> SimpleNamespace:
    """Everything the loops handled row by row: repeated node ids, edges to
    missing nodes, self-loops, zero, NaN and missing lengths, parallel arcs,
    None / multi-part / zero-length / reversed geometries, a geometry whose
    first point is equidistant from both endpoints, one-way and two-way arcs."""
    rng = np.random.default_rng(seed)
    n = 120
    ids = list(range(1000, 1000 + n)) + [1003, 1017]  # two ids repeated (last row wins)
    xy = rng.uniform(0, 2_000, size=(len(ids), 2))
    xy[-1] = xy[17 - 0] + 0.0  # a repeated id at the same place as its first row
    nodes = pd.DataFrame({"osmid": ids, "x": xy[:, 0], "y": xy[:, 1]})
    last = {node_id: tuple(point) for node_id, point in zip(ids, xy, strict=True)}
    rows: list[dict[str, Any]] = []
    for k in range(700):
        u, v = (int(i) for i in rng.choice(ids[:n], size=2))
        if k % 97 == 0:
            v = u  # self-loop
        if k % 89 == 0:
            v = 99_999  # no such node
        pu, pv = last.get(u, (0.0, 0.0)), last.get(v, (0.0, 0.0))
        mid = (
            (pu[0] + pv[0]) / 2 + rng.normal(0, 20),
            (pu[1] + pv[1]) / 2 + rng.normal(0, 20),
        )
        geometry: Any = LineString([pu, mid, pv])
        roll = k % 11
        if roll == 1:
            geometry = LineString([pv, mid, pu])  # stored backwards
        elif roll == 2:
            geometry = None
        elif roll == 3:
            geometry = MultiLineString([[pu, mid], [mid, pv]])
        elif roll == 4:
            geometry = LineString([pu, pu])  # zero length
        elif roll == 5:
            centre = ((pu[0] + pv[0]) / 2, (pu[1] + pv[1]) / 2)
            geometry = LineString([centre, pv])  # first point equidistant: a tie
        length: Any = float(geometry.length) if geometry is not None else 100.0
        if k % 13 == 0:
            length = 0.0  # straight-line fallback
        elif k % 17 == 0:
            length = float("nan")
        rows.append({"u": u, "v": v, "key": 0, "length": length, "geometry": geometry})
        if k % 7 == 0:
            rows.append(
                {
                    "u": v,
                    "v": u,
                    "key": 0,
                    "length": length * 1.01,
                    "geometry": geometry,
                }
            )
        if k % 23 == 0:
            rows.append(
                {"u": u, "v": v, "key": 1, "length": length * 0.9, "geometry": geometry}
            )
        if k % 29 == 0:
            rows.append(
                {"u": u, "v": v, "key": 2, "length": float("nan"), "geometry": geometry}
            )
    return SimpleNamespace(nodes=nodes, edges=pd.DataFrame(rows))


def _assert_same_graph(
    expected: tuple[Any, Any, dict[Any, int]], actual: tuple[Any, Any, dict[Any, int]]
) -> None:
    (g0, kd0, ids0), (g1, kd1, ids1) = expected, actual
    assert list(ids1.items()) == list(ids0.items())
    assert [g1[i] for i in g1.node_indices()] == [g0[i] for i in g0.node_indices()]
    e0, e1 = list(g0.weighted_edge_list()), list(g1.weighted_edge_list())
    assert [(a, b) for a, b, _w in e1] == [(a, b) for a, b, _w in e0]
    assert np.array_equal([w for *_ab, w in e1], [w for *_ab, w in e0], equal_nan=True)
    assert np.array_equal(kd1.data, kd0.data)


def _assert_same_index(expected: _EdgeIndex, actual: _EdgeIndex) -> None:
    assert actual.endpoints == expected.endpoints
    assert np.array_equal(actual.lengths, expected.lengths)
    assert np.array_equal(actual.scales, expected.scales)
    assert (actual.forward_ok, actual.backward_ok) == (
        expected.forward_ok,
        expected.backward_ok,
    )
    assert len(actual.geoms) == len(expected.geoms)
    assert all(
        shapely.equals_exact(a, b, tolerance=0)
        for a, b in zip(actual.geoms, expected.geoms, strict=True)
    )


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize("bidirectional", [True, False], ids=["symmetric", "directed"])
def test_array_builders_build_what_the_row_loops_built(
    seed: int, bidirectional: bool
) -> None:
    tables = _adversarial_tables(seed)
    expected = _rx_tables_loop(tables, bidirectional=bidirectional)
    actual = _build_rx_network_tables(tables, bidirectional=bidirectional)
    _assert_same_graph(expected, actual)
    nid_to_idx = expected[2]
    _assert_same_index(
        _edge_index_loop(tables, nid_to_idx, bidirectional=bidirectional),
        _build_edge_index_tables(tables, nid_to_idx, bidirectional=bidirectional),
    )


def test_the_fixture_reaches_every_awkward_case() -> None:
    """The parity test is only as good as its fixture."""
    tables = _adversarial_tables(1)
    lengths = tables.edges["length"]
    assert tables.nodes["osmid"].duplicated().any()
    assert (tables.edges["u"] == tables.edges["v"]).any()
    assert (~tables.edges["v"].isin(tables.nodes["osmid"])).any()
    assert (lengths == 0.0).any() and lengths.isna().any()
    assert tables.edges.duplicated(["u", "v"]).any()
    kinds = {
        type(g).__name__ if g is not None else None for g in tables.edges["geometry"]
    }
    assert {"LineString", "MultiLineString", None} <= kinds
    # ...including the near-tie orientation, which the array build hands back
    # to math.dist: a geometry starting (almost) as far from u as from v.
    xy = {row.osmid: (row.x, row.y) for row in tables.nodes.itertuples(index=False)}
    ties = 0
    for row in tables.edges.itertuples(index=False):
        g = row.geometry
        if (
            g is None
            or g.geom_type != "LineString"
            or g.length == 0
            or row.u not in xy
            or row.v not in xy
        ):
            continue
        to_u = math.dist(g.coords[0], xy[row.u]) ** 2
        to_v = math.dist(g.coords[0], xy[row.v]) ** 2
        ties += abs(to_u - to_v) <= 1e-9 * max(to_u, to_v)
    assert ties > 0


def test_edge_index_endpoints_share_the_node_index_objects() -> None:
    """Endpoints reuse the int objects ``nid_to_idx`` already holds, as the row
    loop did. Fresh ints per endpoint held 3.4M extra objects (+103 MiB on
    London) for a whole indicator phase. Past 256 nodes, so CPython's small-int
    cache cannot make the check pass by itself."""
    n = 1_000
    nodes = pd.DataFrame({"osmid": range(n), "x": np.arange(n) * 10.0, "y": 0.0})
    edges = pd.DataFrame(
        {
            "u": range(n - 1),
            "v": range(1, n),
            "key": 0,
            "length": 10.0,
            "geometry": [
                LineString([(i * 10.0, 0.0), (i * 10.0 + 10.0, 0.0)])
                for i in range(n - 1)
            ],
        }
    )
    tables = SimpleNamespace(nodes=nodes, edges=edges)
    _graph, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    index = _build_edge_index_tables(tables, nid_to_idx)

    shared = {id(value) for value in nid_to_idx.values()}
    assert all(id(a) in shared and id(b) in shared for a, b in index.endpoints)
