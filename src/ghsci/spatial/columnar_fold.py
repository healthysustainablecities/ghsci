"""Columnar engine for the legacy fold, on arrays.

Legacy GHSCI built its street network with OSMnx's directed read, simplified it,
folded it into an undirected graph with networkx's ``to_undirected`` and pruned the
short dead ends. The result depends on details of how OSMnx and networkx order and
number the edges they create (which end a street is stored from, which key a
parallel street gets), so a faster build has to reproduce those details, not just
the topology. This module is that build: no graph object, no Shapely geometry per
edge, no DuckDB import (the reader hands it ``RawWayTables``).

The stages, in the order ``network.py::_build_osmnx_graph`` runs them, each a pure
function from a :class:`FoldGraph` to another:

``build_arcs`` (the directed arcs OSMnx creates) -> ``truncate_to_polygon`` ->
``largest_component`` -> ``simplify`` -> ``count_streets`` -> ``truncate_to_polygon``
-> ``largest_component`` -> [``keep_components``] -> ``fold`` -> ``prune``.

Where networkx's behaviour cannot be reproduced from the arrays alone (it iterates a
set instead of the nodes in order when a subgraph keeps under half of them) the
stage raises :class:`FoldUnsupported`, and the caller builds the network with
OSMnx itself. Each rule the stages reproduce is pinned by a test against OSMnx's and
networkx's own code (``tests/unit/test_columnar_fold_*.py``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

import geopandas as gpd
import numpy as np
import numpy.typing as npt
import osmnx as ox
from pyrosm.graph_simplify import detect_endpoints
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from ghsci.spatial.columnar_network import ColumnarNetworkBuildError
from ghsci.storage.interfaces.osm_network import RawWayTables

Int64 = npt.NDArray[np.int64]
Float64 = npt.NDArray[np.float64]
Bool = npt.NDArray[np.bool_]

# OSMnx's ``_add_paths``: the values of the ``oneway`` tag that make a way one-way,
# and those among them that mean "against the order of its nodes". The reader has
# already turned them into booleans; they are named here so a change in OSMnx shows
# up in the tests that compare this module with it.
ONEWAY_VALUES = frozenset({"yes", "true", "1", "-1", "reverse", "T", "F"})
REVERSED_ONEWAY_VALUES = frozenset({"-1", "reverse", "T"})

NO_PATH = -1


class FoldUnsupported(ColumnarNetworkBuildError):
    """The engine cannot promise OSMnx's exact result for this input; build the
    network with OSMnx. ``error_code`` says why."""


@dataclass(slots=True)
class FoldGraph:
    """A directed multigraph on arrays: OSMnx's graph, as the fold works on it.

    ``node_id``, ``lon`` and ``lat`` are the nodes in id order, the order of OSMnx's
    node dict. ``u`` and ``v`` are positions in those arrays, and the arcs stay in
    the order OSMnx added them: the first arc between two nodes is the one OSMnx
    reads attributes from, and a node's successors are listed by the first arc that
    reached them. ``key`` is the multigraph key, ``length`` the great-circle
    distance OSMnx stores (or the sum along a simplified edge), ``highway`` an index
    into ``highway_values`` and ``way`` the OSM id of the way the arc comes from; a
    simplified edge merging ways has a negative ``way`` that indexes ``way_sets``
    (as ``-1 - way``).

    A simplified edge also has a geometry: ``path[i]`` is the index of its path in
    ``path_ptr`` / ``path_lon`` / ``path_lat`` (the vertices, concatenated), or
    ``NO_PATH`` for an edge between two nodes with nothing between them.
    ``street_count``, when set, is one count per node, carried through the subgraphs
    (the build takes it on the guarded graph and keeps it for the nodes that stay).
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
    path: Int64
    path_ptr: Int64
    path_lon: Float64
    path_lat: Float64
    way_sets: tuple[tuple[int, ...], ...] = ()
    simplified: bool = False
    street_count: Int64 | None = None

    @property
    def nodes(self) -> int:
        return int(self.node_id.shape[0])

    @property
    def arcs(self) -> int:
        return int(self.u.shape[0])


def build_arcs(tables: RawWayTables) -> FoldGraph:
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
    key = _keys(u.astype(np.int64), v.astype(np.int64), nodes)
    lon, lat = tables.lon, tables.lat
    length = np.asarray(
        ox.distance.great_circle(lat[u], lon[u], lat[v], lon[v]), dtype=np.float64
    )
    return FoldGraph(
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
        path=np.full(u.shape[0], NO_PATH, dtype=np.int64),
        path_ptr=np.zeros(1, dtype=np.int64),
        path_lon=np.zeros(0, dtype=np.float64),
        path_lat=np.zeros(0, dtype=np.float64),
    )


def _keys(u: Int64, v: Int64, nodes: int, earlier: Int64 | None = None) -> Int64:
    """The key the multigraph gives each arc: the arcs before it on its ordered pair
    (``earlier`` counts arcs already there, for edges added to a built graph)."""
    pair_code = u * nodes + v
    by_pair = np.lexsort((np.arange(pair_code.shape[0]), pair_code))
    first_of_pair = np.searchsorted(pair_code[by_pair], pair_code[by_pair], side="left")
    key = np.empty(pair_code.shape[0], dtype=np.int64)
    key[by_pair] = np.arange(pair_code.shape[0]) - first_of_pair
    return key if earlier is None else key + earlier


def successors_in_order(graph: FoldGraph) -> tuple[Int64, Int64, Int64]:
    """The graph's adjacency as ``(node, successor, key)`` rows in the order
    ``G.edges(keys=True)`` visits them: nodes in order, each node's successors by the
    first arc that reached them, each pair's keys in order. The seed of the walk's
    adjacency and the form the tests compare with OSMnx's graph."""
    pair_code = graph.u * graph.nodes + graph.v
    _, first_arrival, inverse = np.unique(
        pair_code, return_index=True, return_inverse=True
    )
    order = np.lexsort((graph.key, first_arrival[inverse], graph.u))
    return graph.u[order], graph.v[order], graph.key[order]


# ---------------------------------------------------------------------------- subgraphs
def subgraph(graph: FoldGraph, keep: Bool) -> FoldGraph:
    """The nodes where ``keep`` and the arcs between them, in the same order. What
    networkx's ``remove_nodes_from`` leaves; ``largest_component`` and the
    truncations are built on it."""
    new_index = np.cumsum(keep) - 1
    keep_arc = keep[graph.u] & keep[graph.v]
    return replace(
        graph,
        node_id=graph.node_id[keep],
        lon=graph.lon[keep],
        lat=graph.lat[keep],
        u=new_index[graph.u[keep_arc]],
        v=new_index[graph.v[keep_arc]],
        key=graph.key[keep_arc],
        length=graph.length[keep_arc],
        way=graph.way[keep_arc],
        highway=graph.highway[keep_arc],
        path=graph.path[keep_arc],
        street_count=None if graph.street_count is None else graph.street_count[keep],
    )


def truncate_to_polygon(graph: FoldGraph, polygon: Any) -> FoldGraph:
    """``ox.truncate.truncate_graph_polygon(truncate_by_edge=False)``: keep the nodes
    whose point intersects ``polygon`` (EPSG:4326, as the nodes are), by OSMnx's own
    membership function, which cuts the polygon into quadrats and so can disagree at
    the edges with a plain ``intersects``."""
    points = gpd.GeoSeries(
        gpd.points_from_xy(graph.lon, graph.lat), index=graph.node_id
    )
    inside = ox.utils_geo._intersect_index_quadrats(points, polygon)  # noqa: SLF001
    keep = np.isin(
        graph.node_id, np.fromiter(inside, dtype=np.int64, count=len(inside))
    )
    if not keep.any():
        raise ColumnarNetworkBuildError(
            "No selected OSM network nodes fall inside the area.",
            error_code="osm_network_graph_empty",
        )
    return subgraph(graph, keep)


def _weak_components(graph: FoldGraph) -> tuple[int, Int64]:
    nodes = graph.nodes
    adjacency = coo_matrix(
        (np.ones(graph.arcs, dtype=np.uint8), (graph.u, graph.v)),
        shape=(nodes, nodes),
    ).tocsr()
    count, labels = connected_components(adjacency, directed=False)
    return int(count), labels.astype(np.int64)


def _keeps_order(kept: int, nodes: int) -> bool:
    """Whether networkx lists a subgraph's nodes in the graph's order. It iterates the
    kept set instead when that set holds under half the nodes (``FilterAtlas``)."""
    return 2 * kept >= nodes


def largest_component(graph: FoldGraph, stage: str) -> FoldGraph:
    """``ox.truncate.largest_component(strongly=False)``: the graph unchanged if it is
    connected, else its largest weakly connected component, the first in node order
    among equals (``max(key=len)``)."""
    nodes = graph.nodes
    count, labels = _weak_components(graph)
    if count <= 1:
        return graph
    sizes = np.bincount(labels)
    first_node = np.full(count, nodes, dtype=np.int64)
    np.minimum.at(first_node, labels, np.arange(nodes))  # components come in node order
    candidates = np.flatnonzero(sizes == sizes.max())
    chosen = candidates[np.argmin(first_node[candidates])]
    keep = labels == chosen
    if not _keeps_order(int(keep.sum()), nodes):
        raise FoldUnsupported(
            f"The {stage} component keeps under half the nodes, so networkx lists "
            "them in set order.",
            error_code="columnar_fold_set_order",
        )
    return subgraph(graph, keep)


def keep_components(graph: FoldGraph, minimum: int) -> FoldGraph:
    """The ``connection_threshold`` step: keep the weak components of at least
    ``minimum`` nodes (``graph.subgraph(kept_nodes).copy()`` in the OSMnx build)."""
    count, labels = _weak_components(graph)
    keep = np.bincount(labels, minlength=count)[labels] >= minimum
    if not keep.any():
        raise ColumnarNetworkBuildError(
            "The connection threshold removed every network component.",
            error_code="osm_network_graph_empty",
        )
    if not _keeps_order(int(keep.sum()), graph.nodes):
        raise FoldUnsupported(
            "The components over the threshold are under half the nodes, so "
            "networkx lists them in set order.",
            error_code="columnar_fold_set_order",
        )
    return subgraph(graph, keep)


# ---------------------------------------------------------------------------- simplify
def _endpoints(graph: FoldGraph) -> Bool:
    """OSMnx's ``_is_endpoint`` (rules 1-3) for every node. A node with no arc is an
    endpoint; ``detect_endpoints`` cannot take an empty arc array."""
    if graph.arcs == 0:
        return np.ones(graph.nodes, dtype=bool)
    return np.asarray(detect_endpoints(graph.u, graph.v, graph.nodes), dtype=bool)


def _distinct(path_of_hop: Int64, values: Int64, paths: int, merge: Any) -> Int64:
    """One value per path: the hops' common value, else ``merge`` of their distinct
    values (sorted), which turns the tuple into a value of its own."""
    if paths == 0:
        return np.zeros(0, dtype=np.int64)
    order = np.lexsort((values, path_of_hop))
    path, value = path_of_hop[order], values[order]
    first = np.ones(path.shape[0], dtype=bool)
    first[1:] = (path[1:] != path[:-1]) | (value[1:] != value[:-1])
    path, value = path[first], value[first]
    per_path = np.bincount(path, minlength=paths)
    start = np.concatenate([[0], np.cumsum(per_path)[:-1]]).astype(np.int64)
    result = value[start].copy()
    for index in np.flatnonzero(per_path > 1):
        result[index] = merge(
            tuple(value[start[index] : start[index] + per_path[index]].tolist())
        )
    return result


def simplify(graph: FoldGraph) -> FoldGraph:
    """``ox.simplification.simplify_graph`` on the directed graph.

    Every endpoint's non-endpoint successor starts a path that ends at the next
    endpoint; the path becomes one edge from the first node to the last, with the
    summed length, the distinct way kinds and ways, and the vertices as its geometry;
    the nodes between go, and then any component left with no endpoint (a ring).
    """
    if graph.simplified:
        raise ValueError("this graph has already been simplified")
    from ghsci.spatial._fold_kernels import walk_paths  # lazy: compiles on first use

    nodes = graph.nodes
    endpoint = _endpoints(graph)
    pair_code = graph.u * nodes + graph.v
    unique_pairs, first_arc, pair_count = np.unique(
        pair_code, return_index=True, return_counts=True
    )
    pair_u, pair_v = unique_pairs // nodes, unique_pairs % nodes
    by_first_arrival = np.lexsort((first_arc, pair_u))
    pair_u, pair_v = pair_u[by_first_arrival], pair_v[by_first_arrival]
    first_arc = first_arc[by_first_arrival].astype(np.int64)
    indptr = np.zeros(nodes + 1, dtype=np.int64)
    np.cumsum(np.bincount(pair_u, minlength=nodes), out=indptr[1:])
    start = np.flatnonzero(endpoint[pair_u] & ~endpoint[pair_v])
    cand_endpoint = pair_u[start].astype(np.int64)
    cand_successor = pair_v[start].astype(np.int64)

    paths = int(start.shape[0])
    mark = np.zeros(nodes, dtype=np.int64)
    lens = np.zeros(paths, dtype=np.int64)
    empty_i, empty_f = np.zeros(1, dtype=np.int64), np.zeros(1, dtype=np.float64)
    pair_v = pair_v.astype(np.int64)

    def walk(
        *, fill: bool, ptr: Int64, nodes_out: Int64, hops: Int64, total: Float64
    ) -> int:
        return int(
            walk_paths(
                indptr,
                pair_v,
                first_arc,
                graph.length,
                endpoint,
                cand_endpoint,
                cand_successor,
                mark,
                fill,
                ptr,
                lens,
                nodes_out,
                hops,
                total,
            )
        )

    bad = walk(fill=False, ptr=empty_i, nodes_out=empty_i, hops=empty_i, total=empty_f)
    if bad >= 0:
        raise FoldUnsupported(
            "OSMnx would stop at an impossible simplify pattern.",
            error_code="columnar_fold_impossible_pattern",
        )
    ptr = np.zeros(paths + 1, dtype=np.int64)
    np.cumsum(lens, out=ptr[1:])
    path_nodes = np.zeros(int(ptr[-1]), dtype=np.int64)
    hop_arc = np.zeros(int(ptr[-1]) - paths, dtype=np.int64)
    path_length = np.zeros(paths, dtype=np.float64)
    mark[:] = 0
    walk(fill=True, ptr=ptr, nodes_out=path_nodes, hops=hop_arc, total=path_length)

    highway_values = list(graph.highway_values)
    highway_index = {text: i for i, text in enumerate(highway_values)}
    way_sets = list(graph.way_sets)
    way_index = {members: -1 - i for i, members in enumerate(way_sets)}

    def merge_highway(codes: tuple[int, ...]) -> int:
        text = "|".join(sorted({highway_values[c] for c in codes}))
        if text not in highway_index:
            highway_index[text] = len(highway_values)
            highway_values.append(text)
        return highway_index[text]

    def merge_ways(ways: tuple[int, ...]) -> int:
        members = tuple(sorted(ways))
        if members not in way_index:
            way_index[members] = -1 - len(way_sets)
            way_sets.append(members)
        return way_index[members]

    hop_path = np.repeat(np.arange(paths), lens - 1)
    new_highway = _distinct(hop_path, graph.highway[hop_arc], paths, merge_highway)
    new_way = _distinct(hop_path, graph.way[hop_arc], paths, merge_ways)
    origin, destination = path_nodes[ptr[:-1]], path_nodes[ptr[1:] - 1]

    # the key a new edge takes: the arcs already on its ordered pair (a direct arc
    # between two endpoints, say) and the new edges added before it
    base = np.zeros(paths, dtype=np.int64)
    new_code = origin * nodes + destination
    where = np.searchsorted(unique_pairs, new_code)
    found = (where < unique_pairs.shape[0]) & (
        unique_pairs[np.minimum(where, unique_pairs.shape[0] - 1)] == new_code
    )
    base[found] = pair_count[where[found]]
    new_key = _keys(origin, destination, nodes, base)

    interior = np.zeros(nodes, dtype=bool)
    inside = np.ones(path_nodes.shape[0], dtype=bool)
    inside[ptr[:-1]] = False
    inside[ptr[1:] - 1] = False
    interior[path_nodes[inside]] = True
    keep_arc = ~(interior[graph.u] | interior[graph.v])
    simplified = replace(
        graph,
        u=np.concatenate([graph.u[keep_arc], origin]),
        v=np.concatenate([graph.v[keep_arc], destination]),
        key=np.concatenate([graph.key[keep_arc], new_key]),
        length=np.concatenate([graph.length[keep_arc], path_length]),
        way=np.concatenate([graph.way[keep_arc], new_way]),
        highway=np.concatenate([graph.highway[keep_arc], new_highway]),
        highway_values=tuple(highway_values),
        way_sets=tuple(way_sets),
        path=np.concatenate([graph.path[keep_arc], np.arange(paths, dtype=np.int64)]),
        path_ptr=ptr,
        path_lon=graph.lon[path_nodes],
        path_lat=graph.lat[path_nodes],
        simplified=True,
    )
    simplified = subgraph(simplified, ~interior)
    # rings: the components that have no endpoint (judged again, on the new edges)
    if simplified.nodes:
        count, labels = _weak_components(simplified)
        has_endpoint = np.zeros(count, dtype=bool)
        has_endpoint[labels[_endpoints(simplified)]] = True
        simplified = subgraph(simplified, has_endpoint[labels])
    return simplified


# ---------------------------------------------------------------------------- counts
def count_streets(graph: FoldGraph) -> Int64:
    """``ox.stats.count_streets_per_node`` for every node: the streets that reach it,
    counted on the undirected view. Opposite arcs with the same key are one street,
    so a pair of nodes counts the larger of its two directions' arcs (keys are
    contiguous); any number of loops at a node counts as one, which reaches it twice."""
    nodes = graph.nodes
    if graph.arcs == 0:
        return np.zeros(nodes, dtype=np.int64)
    low, high = np.minimum(graph.u, graph.v), np.maximum(graph.u, graph.v)
    backwards = graph.u > graph.v
    code = (low * nodes + high) * 2 + backwards
    distinct, arcs = np.unique(code, return_counts=True)
    pair = distinct // 2
    first = np.ones(pair.shape[0], dtype=bool)
    first[1:] = pair[1:] != pair[:-1]
    start = np.flatnonzero(first)
    streets = np.maximum.reduceat(arcs, start)
    pair = pair[start]
    low_node, high_node = pair // nodes, pair % nodes
    streets = np.where(low_node == high_node, 1, streets)
    counted = np.bincount(low_node, weights=streets, minlength=nodes)
    counted += np.bincount(high_node, weights=streets, minlength=nodes)
    return counted.astype(np.int64)


# ---------------------------------------------------------------------------- fold, prune
@dataclass(slots=True)
class FoldedStreets:
    """The undirected graph ``to_undirected`` makes: one edge per street.

    ``a`` < ``b`` are the ends as networkx reports them (the earlier node first),
    ``path`` the geometry that survived (``NO_PATH``: a straight line between the
    ends), read in the direction it is stored.
    """

    a: Int64
    b: Int64
    key: Int64
    length: Float64
    highway: Int64
    path: Int64
    arcs_read: int
    merged_distinct_ways: int

    @property
    def streets(self) -> int:
        return int(self.a.shape[0])


def fold(graph: FoldGraph) -> FoldedStreets:
    """``graph.to_undirected()``: arcs that are opposite and have the same key become
    one edge. networkx visits the nodes in order and updates an existing edge's
    attributes with each later arc's, so where both arcs carry an attribute the arc
    whose tail is the later node wins, geometry included; one that only an arc has
    stays. The edge is reported from the earlier node."""
    nodes = graph.nodes
    if graph.arcs == 0:
        empty_i, empty_f = np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.float64)
        return FoldedStreets(
            a=empty_i,
            b=empty_i,
            key=empty_i,
            length=empty_f,
            highway=empty_i,
            path=empty_i,
            arcs_read=0,
            merged_distinct_ways=0,
        )
    scale = int(graph.key.max()) + 1 if graph.arcs else 1
    code = (graph.u * nodes + graph.v) * scale + graph.key
    rcode = (graph.v * nodes + graph.u) * scale + graph.key
    by_code = np.argsort(code, kind="stable")
    where = np.minimum(np.searchsorted(code[by_code], rcode), max(graph.arcs - 1, 0))
    mirrored = (
        (code[by_code][where] == rcode) if graph.arcs else np.zeros(0, dtype=bool)
    )
    other = by_code[where] if graph.arcs else by_code
    merged = int(
        (mirrored & (graph.u < graph.v) & (graph.way != graph.way[other])).sum()
    )

    low, high = np.minimum(graph.u, graph.v), np.maximum(graph.u, graph.v)
    later = graph.u > graph.v  # visited after its mirror (or alone)
    order = np.lexsort((later, graph.key, high, low))
    low_s, high_s, key_s = low[order], high[order], graph.key[order]
    group_start = np.ones(order.shape[0], dtype=bool)
    group_start[1:] = (
        (low_s[1:] != low_s[:-1])
        | (high_s[1:] != high_s[:-1])
        | (key_s[1:] != key_s[:-1])
    )
    first_row = np.flatnonzero(group_start)
    last_row = np.flatnonzero(np.concatenate([group_start[1:], [True]]))
    last, first = order[last_row], order[first_row]
    path = np.where(graph.path[last] != NO_PATH, graph.path[last], graph.path[first])
    return FoldedStreets(
        a=low_s[first_row],
        b=high_s[first_row],
        key=key_s[first_row],
        length=graph.length[last],
        highway=graph.highway[last],
        path=path,
        arcs_read=graph.arcs,
        merged_distinct_ways=merged,
    )


def prune(
    folded: FoldedStreets, nodes: int, threshold_m: float | None
) -> tuple[FoldedStreets, Bool, int, int]:
    """legacy's ``prune_short_dangles`` (``_03:231-256``): in one pass, drop the edges
    shorter than ``threshold_m`` that have an end of degree one (degrees taken before
    the pass, loops counting twice), then the nodes left with no edge. Returns the
    streets that stay, the nodes that stay and the two counts removed."""
    if threshold_m is None:
        return folded, np.ones(nodes, dtype=bool), 0, 0
    degree = np.bincount(folded.a, minlength=nodes) + np.bincount(
        folded.b, minlength=nodes
    )
    short_stub = (folded.length < threshold_m) & (
        (degree[folded.a] == 1) | (degree[folded.b] == 1)
    )
    keep = ~short_stub
    remaining = np.bincount(folded.a[keep], minlength=nodes) + np.bincount(
        folded.b[keep], minlength=nodes
    )
    keep_node = remaining > 0
    kept = replace(
        folded,
        a=folded.a[keep],
        b=folded.b[keep],
        key=folded.key[keep],
        length=folded.length[keep],
        highway=folded.highway[keep],
        path=folded.path[keep],
    )
    return kept, keep_node, int(short_stub.sum()), int((~keep_node).sum())
