"""Columnar engine for the legacy fold: the arcs of OSMnx's directed graph.

Legacy GHSCI built its street network with OSMnx's directed read, simplified it,
folded it into an undirected graph with networkx's ``to_undirected`` and pruned the
short dead ends. The result depends on details of how OSMnx and networkx order and
number the edges they create (which end a street is stored from, which key a
parallel street gets), so a faster build has to reproduce those details, not just
the topology. This module is that build, on arrays: no graph object, no Shapely
geometry per edge, no DuckDB import (the reader hands it ``RawWayTables``).

What is here so far is the first stage, :func:`build_arcs`: the directed arcs in the
order OSMnx creates them, with the keys it gives them and the lengths it measures.
Everything the later stages (the walk, the fold, the prune) need to reproduce is a
consequence of that order, so it is fixed and tested first against OSMnx's own
graph construction (``tests/unit/test_columnar_fold_arcs.py``).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import numpy.typing as npt
import osmnx as ox

from ghsci.storage.interfaces.osm_network import RawWayTables

Int64 = npt.NDArray[np.int64]
Float64 = npt.NDArray[np.float64]

# OSMnx's ``_add_paths``: the values of the ``oneway`` tag that make a way one-way,
# and those among them that mean "against the order of its nodes". The reader has
# already turned them into booleans; they are named here so a change in OSMnx shows
# up in the tests that compare this module with it.
ONEWAY_VALUES = frozenset({"yes", "true", "1", "-1", "reverse", "T", "F"})
REVERSED_ONEWAY_VALUES = frozenset({"-1", "reverse", "T"})


@dataclass(slots=True)
class DirectedArcs:
    """The arcs of OSMnx's directed graph, in the order OSMnx adds them.

    ``node_id``, ``lon`` and ``lat`` are the graph's nodes in id order, which is the
    order of OSMnx's node dict (its elements arrive sorted by id). ``u`` and ``v``
    are positions in those arrays. ``key`` is the key the multigraph gives the arc:
    the number of arcs before it on the same ordered pair of nodes. ``length`` is
    the great-circle distance OSMnx stores, from one vector call over all arcs.
    ``way`` is the OSM id of the way the arc comes from and ``highway`` indexes
    ``highway_values``.
    """

    node_id: Int64
    lon: Float64
    lat: Float64
    u: Int64
    v: Int64
    key: Int64
    length: Float64
    way: Int64
    highway: Int64
    highway_values: tuple[str, ...]

    @property
    def arcs(self) -> int:
        return int(self.u.shape[0])


def build_arcs(tables: RawWayTables) -> DirectedArcs:
    """The directed arcs of ``tables`` as ``ox.graph_from_xml(bidirectional=False)``
    creates them.

    Per way, in id order: consecutive repeats of a node are dropped (``_convert_path``);
    a way tagged against its node order has the list of nodes reversed first; the arcs
    of the list's consecutive pairs follow in order, and then, for a way that is not
    one-way, the same pairs reversed, in the same order (``_add_paths``). Keys count
    the earlier arcs on the same ordered pair; lengths are measured per arc, on whole
    arrays, because a scalar call does not give the same bits as a vector one.
    """
    node_id = tables.node_id
    way_count = int(tables.way_id.shape[0])
    ref = np.searchsorted(node_id, tables.ref_node)
    if ref.size and not np.array_equal(
        node_id[np.minimum(ref, node_id.size - 1)], tables.ref_node
    ):
        raise ValueError("a way references a node that is not in the tables")
    way = tables.ref_way.astype(np.int64)

    # OSMnx drops a node that repeats the one before it within a way.
    keep = np.ones(ref.shape[0], dtype=bool)
    keep[1:] = (way[1:] != way[:-1]) | (ref[1:] != ref[:-1])
    way_k, node_k = way[keep], ref[keep]
    same_way = way_k[1:] == way_k[:-1]
    a, b, pair_way = node_k[:-1][same_way], node_k[1:][same_way], way_k[:-1][same_way]
    position = np.arange(pair_way.shape[0]) - np.searchsorted(
        pair_way, pair_way, side="left"
    )
    pairs_in_way = np.bincount(pair_way, minlength=way_count)[pair_way]

    reverse = tables.way_reversed[pair_way]
    two_way = ~tables.way_oneway[pair_way]
    # first block: the pairs in the way's order (last pair first for a reversed
    # one-way, whose node list OSMnx reverses); second block: a two-way's reverse arcs
    u0 = np.where(reverse, b, a)
    v0 = np.where(reverse, a, b)
    order0 = np.where(reverse, pairs_in_way - 1 - position, position)
    u = np.concatenate([u0, b[two_way]])
    v = np.concatenate([v0, a[two_way]])
    arc_way = np.concatenate([pair_way, pair_way[two_way]])
    block = np.concatenate(
        [
            np.zeros(u0.shape[0], dtype=np.int8),
            np.ones(int(two_way.sum()), dtype=np.int8),
        ]
    )
    order = np.concatenate([order0, position[two_way]])
    arrival = np.lexsort((order, block, arc_way))
    u, v, arc_way = u[arrival], v[arrival], arc_way[arrival]

    nodes = node_id.shape[0]
    pair_code = u.astype(np.int64) * nodes + v
    by_pair = np.lexsort((np.arange(pair_code.shape[0]), pair_code))
    first_of_pair = np.searchsorted(pair_code[by_pair], pair_code[by_pair], side="left")
    key = np.empty(pair_code.shape[0], dtype=np.int64)
    key[by_pair] = np.arange(pair_code.shape[0]) - first_of_pair

    lon, lat = tables.lon, tables.lat
    length = np.asarray(
        ox.distance.great_circle(lat[u], lon[u], lat[v], lon[v]), dtype=np.float64
    )
    return DirectedArcs(
        node_id=node_id,
        lon=lon,
        lat=lat,
        u=u.astype(np.int64),
        v=v.astype(np.int64),
        key=key,
        length=length,
        way=tables.way_id[arc_way],
        highway=tables.way_highway[arc_way].astype(np.int64),
        highway_values=tables.highway_values,
    )


def successors_in_order(arcs: DirectedArcs) -> tuple[Int64, Int64, Int64]:
    """The graph's adjacency as ``(node, successor, key)`` rows in the order
    ``G.edges(keys=True)`` visits them: nodes in order, each node's successors by the
    first arc that reached them, each pair's keys in order. The seed of the walk's
    adjacency and the form the tests compare with OSMnx's graph."""
    pair_code = arcs.u * arcs.node_id.shape[0] + arcs.v
    _, first_arrival, inverse = np.unique(
        pair_code, return_index=True, return_inverse=True
    )
    order = np.lexsort((arcs.key, first_arrival[inverse], arcs.u))
    return arcs.u[order], arcs.v[order], arcs.key[order]
