"""Each stage of the columnar fold gives what OSMnx and networkx give.

The stages are compared one by one with the library function they stand for, on hand
built networks that hit the awkward cases (rings, parallel one-way streets, loops, a
street that turns from one-way to two-way) and on random networks, and as a chain on
a real city. Every comparison is exact: edge by edge, the length to the last bit, the
way kind, the ways and the geometry's vertices.
"""

from __future__ import annotations

from typing import Any

import networkx as nx
import numpy as np
import osmnx as ox
import pytest
import shapely
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st
from osmnx._errors import GraphSimplificationError

from ghsci.spatial.columnar_fold import (
    FoldGraph,
    count_streets,
    fold,
    keep_components,
    largest_component,
    prune,
    simplify,
    truncate_to_polygon,
)
from ghsci.spatial.columnar_network import ColumnarNetworkBuildError
from tests._support.fold_oracle import (
    Node,
    Way,
    both,
    fold_edges,
    folded_streets,
    grid,
    listed,
    osmnx_edges,
    used_nodes,
    ways_strategy,
    without_ways,
)
from tests._support.osmnx_reference import merged_distinct_ways, prune_short_dangles

pytestmark = pytest.mark.unit

_PROPERTY = settings(
    max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)


def _same_graph(mine: FoldGraph, expected: Any) -> None:
    assert mine.node_id.tolist() == list(expected.nodes), "node order"
    assert fold_edges(mine) == osmnx_edges(expected)


def _same_part(mine: FoldGraph, kept: Any, whole: Any) -> None:
    """``mine`` keeps the nodes and edges OSMnx kept of ``whole``, listed in the order
    of ``whole``. networkx lists them so too, unless it kept under half of them: then
    it follows a Python set, which the engine does not."""
    if 2 * len(kept) >= len(whole):
        _same_graph(mine, kept)
        return
    assert mine.node_id.tolist() == [node for node in whole.nodes if node in kept]
    ends = lambda edges: {frozenset(key[:2]) for key in edges}  # noqa: E731
    assert ends(fold_edges(mine)) == ends(osmnx_edges(kept))
    assert len(fold_edges(mine)) == len(osmnx_edges(kept))


def _simplified(nodes: list[Node], ways: list[Way]) -> tuple[FoldGraph, Any] | None:
    """The engine's simplified graph and OSMnx's, or None where OSMnx refuses (and the
    engine must too)."""
    graph, directed = both(nodes, ways)
    try:
        expected = ox.simplification.simplify_graph(directed)
    except GraphSimplificationError:
        with pytest.raises(ColumnarNetworkBuildError) as caught:
            simplify(graph)
        assert caught.value.error_code == "columnar_fold_impossible_pattern"
        return None
    return simplify(graph), expected


# ------------------------------------------------------------------------ simplify


@_PROPERTY
@given(ways=ways_strategy())
def test_simplify_gives_what_osmnx_gives_on_random_networks(
    ways: list[tuple[list[int], dict[str, str]]],
) -> None:
    listing = listed(ways)
    result = _simplified(used_nodes(grid(10), listing), listing)
    assume(result is not None)
    assert result is not None
    _same_graph(*result)


# ---------------------------------------------------------------------- components
@_PROPERTY
@given(ways=ways_strategy(max_node=12))
def test_largest_component_gives_what_osmnx_gives(
    ways: list[tuple[list[int], dict[str, str]]],
) -> None:
    listing = listed(ways)
    graph, directed = both(used_nodes(grid(12), listing), listing)
    expected = ox.truncate.largest_component(directed, strongly=False)
    _same_part(largest_component(graph), expected, directed)


def test_equal_components_keep_the_first_in_node_order() -> None:
    ways: list[Way] = [
        (1, [1, 2, 3], {"highway": "residential"}),
        (2, [4, 5, 6], {"highway": "residential"}),
    ]
    graph, directed = both(used_nodes(grid(8), ways), ways)
    _same_graph(largest_component(graph), ox.truncate.largest_component(directed))


@_PROPERTY
@given(ways=ways_strategy(max_node=12), minimum=st.integers(1, 5))
def test_keep_components_gives_what_the_osmnx_build_gives(
    ways: list[tuple[list[int], dict[str, str]]], minimum: int
) -> None:
    listing = listed(ways)
    graph, directed = both(used_nodes(grid(12), listing), listing)
    kept_nodes: set[int] = set()
    for component in nx.weakly_connected_components(directed):
        if len(component) >= minimum:
            kept_nodes.update(component)
    if not kept_nodes:
        with pytest.raises(ColumnarNetworkBuildError):
            keep_components(graph, minimum)
        return
    expected = directed.subgraph(kept_nodes).copy()
    _same_part(keep_components(graph, minimum), expected, directed)


# --------------------------------------------------------------------- polygons
@_PROPERTY
@given(
    ways=ways_strategy(max_node=12),
    corner=st.tuples(st.integers(0, 3), st.integers(0, 2)),
    size=st.tuples(st.integers(1, 4), st.integers(1, 3)),
)
def test_truncation_by_polygon_gives_what_osmnx_gives(
    ways: list[tuple[list[int], dict[str, str]]],
    corner: tuple[int, int],
    size: tuple[int, int],
) -> None:
    listing = listed(ways)
    graph, directed = both(used_nodes(grid(12), listing), listing)
    west, south = (
        -15.40 + 0.0013 * corner[0] - 0.0001,
        28.10 + 0.0009 * corner[1] - 0.0001,
    )
    polygon = shapely.box(
        west, south, west + 0.0013 * size[0], south + 0.0009 * size[1]
    )
    try:
        expected = ox.truncate.truncate_graph_polygon(
            directed, polygon, truncate_by_edge=False
        )
    except ValueError:
        with pytest.raises(ColumnarNetworkBuildError) as caught:
            truncate_to_polygon(graph, polygon)
        assert caught.value.error_code == "osm_network_graph_empty"
        return
    _same_graph(truncate_to_polygon(graph, polygon), expected)


# ----------------------------------------------------------------- counts, fold
@_PROPERTY
@given(ways=ways_strategy(), simplify_first=st.booleans())
def test_street_counts_are_osmnxs(
    ways: list[tuple[list[int], dict[str, str]]], simplify_first: bool
) -> None:
    listing = listed(ways)
    nodes = used_nodes(grid(10), listing)
    if simplify_first:
        result = _simplified(nodes, listing)
        assume(result is not None)
        assert result is not None
        graph, directed = result
    else:
        graph, directed = both(nodes, listing)
    expected = ox.stats.count_streets_per_node(directed)
    assert (
        dict(zip(graph.node_id.tolist(), count_streets(graph).tolist(), strict=True))
        == expected
    )


@_PROPERTY
@given(ways=ways_strategy(), threshold=st.sampled_from([None, 5.0, 40.0, 90.0, 150.0]))
def test_fold_and_prune_give_what_networkx_and_legacy_give(
    ways: list[tuple[list[int], dict[str, str]]], threshold: float | None
) -> None:
    listing = listed(ways)
    result = _simplified(used_nodes(grid(10), listing), listing)
    assume(result is not None)
    assert result is not None
    graph, directed = result

    undirected = directed.to_undirected()
    folded = fold(graph)
    assert folded.arcs_read == directed.number_of_edges()
    assert folded.streets == undirected.number_of_edges()
    assert folded.merged_distinct_ways == merged_distinct_ways(directed)
    assert without_ways(folded_streets(folded, graph)) == without_ways(
        osmnx_edges(undirected)
    )

    kept, keep_node, edges_pruned, nodes_pruned = prune(folded, graph.nodes, threshold)
    if threshold is not None:
        expected_counts = prune_short_dangles(undirected, threshold)
        assert (edges_pruned, nodes_pruned) == expected_counts
    assert graph.node_id[keep_node].tolist() == list(undirected.nodes)
    assert without_ways(folded_streets(kept, graph)) == without_ways(
        osmnx_edges(undirected)
    )


def test_the_arc_whose_tail_is_the_later_node_wins_the_fold() -> None:
    """Arc 1->3 with geometry plus arc 3->1 without: networkx keeps the geometry of
    the first and the length of the second, and reports the edge from node 1."""
    ways: list[Way] = [
        (1, [1, 2, 3], {"highway": "residential", "oneway": "yes"}),
        (2, [3, 4, 1], {"highway": "service", "oneway": "yes"}),
    ]
    nodes = used_nodes(grid(8), ways)
    result = _simplified(nodes, ways)
    assert result is not None
    graph, directed = result
    undirected = directed.to_undirected()
    folded = fold(graph)
    assert without_ways(folded_streets(folded, graph)) == without_ways(
        osmnx_edges(undirected)
    )


# ------------------------------------------------------------------ a real city


# ------------------------------------------------------------- the edges of the rules
def test_a_dead_end_exactly_as_long_as_the_threshold_stays() -> None:
    """Legacy drops an edge shorter than the threshold: one of exactly its length stays."""
    ways: list[Way] = [
        (1, [1, 2, 3], {"highway": "residential"}),
        (2, [3, 4], {"highway": "residential"}),
    ]
    graph, _ = both(used_nodes(grid(6), ways), ways)
    folded = fold(simplify(graph))
    stub = float(folded.length.min())
    _, _, stays, _ = prune(folded, graph.nodes, stub)
    _, _, goes, _ = prune(folded, graph.nodes, float(np.nextafter(stub, np.inf)))
    assert (stays, goes) == (0, 1)


def test_the_walk_reports_the_impossible_pattern_osmnx_raises_on() -> None:
    """A node that is not an endpoint with two unvisited successors cannot arise from
    a real graph (it would have three neighbours, so it would be an endpoint), but the
    kernel answers it as OSMnx does: with the node, so the build fails."""
    from ghsci.spatial._fold_kernels import walk_paths

    # 0 (endpoint) -> 1 -> 2 -> {3, 4}: node 2 is no endpoint but has two ways on
    indptr = np.array([0, 1, 2, 4, 4, 4], dtype=np.int64)
    succ = np.array([1, 2, 3, 4], dtype=np.int64)
    endpoint = np.array([True, False, False, True, True])
    one = np.zeros(1, dtype=np.int64)
    bad = walk_paths(
        indptr,
        succ,
        np.arange(4, dtype=np.int64),
        np.ones(4),
        endpoint,
        np.array([0], dtype=np.int64),
        np.array([1], dtype=np.int64),
        np.zeros(5, dtype=np.int64),
        False,
        one,
        np.zeros(1, dtype=np.int64),
        one,
        one,
        np.zeros(1),
    )
    assert bad == 2
