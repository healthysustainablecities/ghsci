"""Tier 2 — the engine against an independent shortest-path implementation.

``_batch_nearest_distance`` is not just a Dijkstra: it snaps destinations to
EDGES, seeds a virtual super-source with a per-endpoint offset, folds
duplicate seeds by minimum, and (under v1) charges a connector. Every one of
those steps is a place a distance can quietly gain or lose metres, and none of
them is exercised by comparing one Dijkstra to another.

So the reference here is built from the definition rather than from the code:
NetworkX gets the same graph plus an explicit virtual node per destination,
wired with the same offsets the definition says should be charged. Agreement
then means the seeding is right, not merely that two Dijkstras agree.

Randomised over many graphs with a fixed seed, so a failure reproduces.
"""

from __future__ import annotations

import math
import random
from types import SimpleNamespace

import networkx as nx
import pandas as pd
import pytest
from shapely.geometry import LineString, Point

from ghsci.indicators.builtins._accessibility_core import (
    _batch_nearest_distance,
    _build_edge_index_tables,
    _build_rx_network_tables,
    _snap_points_to_edges,
)
from ghsci.indicators.methodology import resolve_methodology

pytestmark = pytest.mark.validation

V0 = resolve_methodology("legacy_v0")
V1 = resolve_methodology("v1")

#: A metric CRS is not needed: the tables carry planar coordinates and an
#: explicit ``length``, and the engine routes on ``length``. Using planar
#: lengths as the routing metric makes the expected answer exact arithmetic
#: rather than a geodesic approximation.
_SEED = 20260902


def _grid_tables(
    rows: int, cols: int, spacing: float = 100.0, length_scale: float = 1.0
):
    """A rectilinear grid, one row per ARC (both directions).

    ``length_scale`` divorces the stored routing ``length`` from the geometry's
    planar length, which is the real network's situation: lengths are geodesic
    while offsets are measured on a projected geometry. With the default of 1.0
    the two agree and v1's unit scaling is a no-op — which is why the callers
    below also exercise a scale that is not 1."""
    xy = {
        r * cols + c: (c * spacing, r * spacing)
        for r in range(rows)
        for c in range(cols)
    }
    nodes = pd.DataFrame(
        {
            "osmid": list(xy),
            "x": [p[0] for p in xy.values()],
            "y": [p[1] for p in xy.values()],
        }
    )
    arcs: list[tuple[int, int]] = []
    for r in range(rows):
        for c in range(cols):
            here = r * cols + c
            if c + 1 < cols:
                arcs += [(here, here + 1), (here + 1, here)]
            if r + 1 < rows:
                arcs += [(here, here + cols), (here + cols, here)]
    edges = pd.DataFrame(
        [
            {
                "u": u,
                "v": v,
                "key": 0,
                "length": math.dist(xy[u], xy[v]) * length_scale,
                "geometry": LineString([xy[u], xy[v]]),
            }
            for u, v in arcs
        ]
    )
    return SimpleNamespace(nodes=nodes, edges=edges), xy


def _reference_graph(tables) -> nx.Graph:
    """The same network as an undirected NetworkX graph keyed by osmid."""
    graph = nx.Graph()
    for row in tables.nodes.itertuples(index=False):
        graph.add_node(row.osmid)
    for row in tables.edges.itertuples(index=False):
        length = float(row.length)
        if graph.has_edge(row.u, row.v):
            length = min(length, graph[row.u][row.v]["weight"])
        graph.add_edge(row.u, row.v, weight=length)
    return graph


def _reference_distances(
    tables,
    xy: dict[int, tuple[float, float]],
    destinations: list[Point],
    *,
    cutoff: float,
    charge_connector: bool,
    scale_offsets: bool = False,
) -> dict[int, float]:
    """Distance from every node to its nearest destination, derived from the
    DEFINITION: each destination becomes a virtual node joined to the two ends
    of the edge it projects onto, at the along-edge offsets (plus the
    perpendicular connector when the methodology charges it)."""
    graph = _reference_graph(tables)
    virtual: list[str] = []
    for i, point in enumerate(destinations):
        best: tuple[float, int, int, float, float] | None = None
        for row in tables.edges.itertuples(index=False):
            line = row.geometry
            along = max(0.0, float(line.project(point)))
            perpendicular = float(point.distance(line.interpolate(along)))
            candidate = (perpendicular, row.u, row.v, along, float(line.length))
            if best is None or candidate[0] < best[0]:
                best = candidate
        assert best is not None
        perpendicular, u, v, along, length = best
        name = f"virtual-{i}"
        virtual.append(name)
        connector = perpendicular if charge_connector else 0.0
        # Under the scaling methodology the along-edge legs are expressed in
        # the ROUTING metric; the perpendicular connector is a straight line
        # off the network and stays planar.
        scale = (graph[u][v]["weight"] / length) if scale_offsets else 1.0
        graph.add_edge(name, u, weight=along * scale + connector)
        graph.add_edge(name, v, weight=(length - along) * scale + connector)

    lengths = nx.multi_source_dijkstra_path_length(graph, virtual, cutoff=cutoff)
    return {
        node: value
        for node, value in lengths.items()
        if not isinstance(node, str)  # drop the virtual nodes themselves
    }


def _engine_distances(tables, destinations: list[Point], *, cutoff: float, policy):
    graph, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    index = _build_edge_index_tables(tables, nid_to_idx)
    by_index = _batch_nearest_distance(
        rx_graph=graph,
        edge_index=index,
        destinations=destinations,
        max_distance_m=cutoff,
        policy=policy,
    )
    idx_to_nid = {idx: nid for nid, idx in nid_to_idx.items()}
    return {idx_to_nid[i]: value for i, value in by_index.items() if i in idx_to_nid}


@pytest.mark.parametrize("policy_name", ["legacy_v0", "v1"])
def test_destinations_at_nodes_match_the_reference(policy_name: str) -> None:
    """The simplest case, where offsets are zero and only the search matters."""
    policy = resolve_methodology(policy_name)
    tables, xy = _grid_tables(5, 5)
    destinations = [Point(*xy[0]), Point(*xy[24])]

    engine = _engine_distances(tables, destinations, cutoff=1000.0, policy=policy)
    reference = _reference_distances(
        tables,
        xy,
        destinations,
        cutoff=1000.0,
        charge_connector=policy.connector_charging,
    )
    assert set(engine) == set(reference)
    for node, value in reference.items():
        assert engine[node] == pytest.approx(value, abs=1e-6), node


@pytest.mark.parametrize("policy_name", ["legacy_v0", "v1"])
def test_mid_edge_and_off_network_destinations_match_the_reference(
    policy_name: str,
) -> None:
    """The case that actually exercises the seeding: destinations that project
    part-way along an edge, some of them off the network entirely (so the
    perpendicular connector is what the two methodologies disagree about)."""
    policy = resolve_methodology(policy_name)
    random = _rng()
    tables, _xy = _grid_tables(5, 5)

    for _trial in range(25):
        destinations = [
            Point(random.uniform(-20.0, 420.0), random.uniform(-20.0, 420.0))
            for _ in range(3)
        ]
        engine = _engine_distances(tables, destinations, cutoff=800.0, policy=policy)
        reference = _reference_distances(
            tables,
            _xy,
            destinations,
            cutoff=800.0,
            charge_connector=policy.connector_charging,
        )
        assert set(engine) == set(reference), destinations
        for node, value in reference.items():
            assert engine[node] == pytest.approx(value, abs=1e-6), (node, destinations)


@pytest.mark.parametrize("policy_name", ["legacy_v0", "v1"])
def test_offsets_are_converted_into_the_routing_metric(policy_name: str) -> None:
    """The unit fix, on a network where the two metrics genuinely differ.

    Every other case here uses a grid whose stored ``length`` equals its planar
    geometry, so the scaling is a no-op and would pass whether or not it
    worked. Here the routing metric is 1.15x the planar one — the real
    geodesic/projected mismatch, exaggerated — so v0 (planar offsets against
    geodesic weights) and v1 (converted offsets) must give different answers,
    and each must match its own reference."""
    policy = resolve_methodology(policy_name)
    tables, xy = _grid_tables(5, 5, length_scale=1.15)
    destinations = [Point(150.0, 30.0), Point(310.0, 210.0)]

    engine = _engine_distances(tables, destinations, cutoff=1500.0, policy=policy)
    reference = _reference_distances(
        tables,
        xy,
        destinations,
        cutoff=1500.0,
        charge_connector=policy.connector_charging,
        scale_offsets=policy.offset_unit_scaling,
    )
    assert set(engine) == set(reference)
    for node, value in reference.items():
        assert engine[node] == pytest.approx(value, abs=1e-6), node


def test_scaling_actually_moves_the_numbers() -> None:
    """Guards the test above from being vacuous: if the scale were ignored,
    the two methodologies would agree once the connector is accounted for."""
    tables, _xy = _grid_tables(5, 5, length_scale=1.15)
    destination = [Point(150.0, 0.0)]  # ON the network, so no connector at all
    v0 = _engine_distances(tables, destination, cutoff=1500.0, policy=V0)
    v1 = _engine_distances(tables, destination, cutoff=1500.0, policy=V1)
    differing = [node for node in v0 if abs(v0[node] - v1[node]) > 1e-6]
    assert differing, "unit scaling changed nothing on a network where it must"


def test_the_connector_is_the_only_difference_between_the_methodologies() -> None:
    """v1 charges the perpendicular hop and v0 does not, so every reachable
    node must be at least as far under v1 — and exactly the connector further
    when one destination dominates."""
    tables, _xy = _grid_tables(4, 4)
    far_off_network = [Point(150.0, 40.0)]  # 40 m from the y=0 street

    v0 = _engine_distances(tables, far_off_network, cutoff=2000.0, policy=V0)
    v1 = _engine_distances(tables, far_off_network, cutoff=2000.0, policy=V1)
    assert set(v0) == set(v1)
    for node in v0:
        assert v1[node] >= v0[node] - 1e-9
        assert v1[node] - v0[node] == pytest.approx(40.0, abs=1e-6)


def test_the_snap_cap_removes_exactly_the_unreachable_destinations() -> None:
    """A destination beyond the cap must not seed the search at all — the
    remaining distances must equal a run where it was never supplied."""
    tables, xy = _grid_tables(4, 4)
    near = Point(150.0, 10.0)
    beyond_cap = Point(150.0, 40_000.0)

    both = _engine_distances(tables, [near, beyond_cap], cutoff=2000.0, policy=V1)
    only_near = _engine_distances(tables, [near], cutoff=2000.0, policy=V1)
    assert both == only_near

    snaps = _snap_points_to_edges(_index_for(tables), [near, beyond_cap], V1)
    assert snaps[0] is not None and snaps[1] is None


def _index_for(tables):
    _graph, _kdtree, nid_to_idx = _build_rx_network_tables(tables)
    return _build_edge_index_tables(tables, nid_to_idx)


def _rng() -> random.Random:
    return random.Random(_SEED)
