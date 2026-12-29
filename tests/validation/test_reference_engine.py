"""Tier 2 — the engine against an independent shortest-path implementation.

``batch_nearest_distance`` is not just a Dijkstra: it snaps destinations to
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
    _build_edge_index_tables,
    _build_rx_network_tables,
)
from ghsci.indicators.methodology import resolve_methodology
from tests._support.nearest_distances import batch_nearest_distance

pytestmark = pytest.mark.validation

V0 = resolve_methodology("legacy_v0")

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
    by_index = batch_nearest_distance(
        rx_graph=graph,
        edge_index=index,
        destinations=destinations,
        max_distance_m=cutoff,
        policy=policy,
    )
    idx_to_nid = {idx: nid for nid, idx in nid_to_idx.items()}
    return {idx_to_nid[i]: value for i, value in by_index.items() if i in idx_to_nid}


def test_destinations_at_nodes_match_the_reference() -> None:
    """The simplest case, where offsets are zero and only the search matters."""
    policy = V0
    tables, xy = _grid_tables(5, 5)
    destinations = [Point(*xy[0]), Point(*xy[24])]

    engine = _engine_distances(tables, destinations, cutoff=1000.0, policy=policy)
    reference = _reference_distances(
        tables,
        xy,
        destinations,
        cutoff=1000.0,
        charge_connector=False,
    )
    assert set(engine) == set(reference)
    for node, value in reference.items():
        assert engine[node] == pytest.approx(value, abs=1e-6), node


def test_mid_edge_and_off_network_destinations_match_the_reference() -> None:
    """The case that actually exercises the seeding: destinations that project
    part-way along an edge, some of them off the network entirely (whose
    perpendicular connector is not charged)."""
    policy = V0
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
            charge_connector=False,
        )
        assert set(engine) == set(reference), destinations
        for node, value in reference.items():
            assert engine[node] == pytest.approx(value, abs=1e-6), (node, destinations)


def test_planar_offsets_against_routing_weights_match_the_reference() -> None:
    """On a network whose routing metric is 1.15x the planar one, offsets stay
    planar against the routing weights, as the reference says."""
    policy = V0
    tables, xy = _grid_tables(5, 5, length_scale=1.15)
    destinations = [Point(150.0, 30.0), Point(310.0, 210.0)]

    engine = _engine_distances(tables, destinations, cutoff=1500.0, policy=policy)
    reference = _reference_distances(
        tables,
        xy,
        destinations,
        cutoff=1500.0,
        charge_connector=False,
        scale_offsets=False,
    )
    assert set(engine) == set(reference)
    for node, value in reference.items():
        assert engine[node] == pytest.approx(value, abs=1e-6), node


def _rng() -> random.Random:
    return random.Random(_SEED)
