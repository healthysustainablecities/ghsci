"""Each stage of the columnar fold gives what OSMnx and networkx give.

The stages are compared one by one with the library function they stand for, on hand
built networks that hit the awkward cases (rings, parallel one-way streets, loops, a
street that turns from one-way to two-way) and on random networks, and as a chain on
a real city. Every comparison is exact: edge by edge, the length to the last bit, the
way kind, the ways and the geometry's vertices.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import networkx as nx
import numpy as np
import osmnx as ox
import pytest
import shapely
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st
from osmnx._errors import GraphSimplificationError

from ghsci.loaders.builtins._legacy_network import (
    merged_distinct_ways,
    prune_short_dangles,
)
from ghsci.spatial.columnar_fold import (
    FoldGraph,
    FoldUnsupported,
    count_streets,
    fold,
    keep_components,
    largest_component,
    prune,
    simplify,
    subgraph,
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

pytestmark = pytest.mark.unit

_PROPERTY = settings(
    max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)


def _same_graph(mine: FoldGraph, expected: Any) -> None:
    assert mine.node_id.tolist() == list(expected.nodes), "node order"
    assert fold_edges(mine) == osmnx_edges(expected)


def _simplified(nodes: list[Node], ways: list[Way]) -> tuple[FoldGraph, Any] | None:
    """The engine's simplified graph and OSMnx's, or None where OSMnx refuses (and the
    engine must hand the network back to it)."""
    graph, directed = both(nodes, ways)
    try:
        expected = ox.simplification.simplify_graph(directed)
    except GraphSimplificationError:
        with pytest.raises(FoldUnsupported) as caught:
            simplify(graph)
        assert caught.value.error_code == "columnar_fold_impossible_pattern"
        return None
    return simplify(graph), expected


# ------------------------------------------------------------------------ simplify
_HAND: dict[str, list[Way]] = {
    "a chain of a two-way street": [(1, [1, 2, 3, 4, 5], {"highway": "residential"})],
    "two streets meeting": [
        (1, [1, 2, 3], {"highway": "residential"}),
        (2, [3, 4, 5], {"highway": "service"}),
        (3, [3, 6, 7], {"highway": "path"}),
    ],
    "a ring, which has no endpoint and goes": [
        (1, [1, 2, 3, 4, 1], {"highway": "residential"})
    ],
    "a one-way ring": [(1, [1, 2, 3, 1], {"highway": "residential", "oneway": "yes"})],
    "a ring hanging on a stub": [
        (1, [1, 2, 3, 4, 1], {"highway": "residential"}),
        (2, [1, 5], {"highway": "service"}),
    ],
    "two parallel one-way streets": [
        (1, [1, 2, 3], {"highway": "residential", "oneway": "yes"}),
        (2, [1, 2, 3], {"highway": "service", "oneway": "yes"}),
    ],
    "a one-way street opposed by a two-way": [
        (1, [1, 2, 3, 4], {"highway": "residential", "oneway": "yes"}),
        (2, [4, 3, 2, 1], {"highway": "residential"}),
    ],
    "a street that turns from one-way to two-way": [
        (1, [1, 2, 3], {"highway": "residential", "oneway": "yes"}),
        (2, [3, 4, 5], {"highway": "residential"}),
    ],
    "a loop on a stem": [
        (1, [1, 2, 3], {"highway": "residential"}),
        (2, [3, 4, 5, 6, 3], {"highway": "residential"}),
    ],
    "a roundabout with three arms": [
        (1, [1, 2, 3, 4, 1], {"highway": "residential", "junction": "roundabout"}),
        (2, [2, 5], {"highway": "residential"}),
        (3, [3, 6], {"highway": "residential"}),
        (4, [4, 7], {"highway": "residential"}),
    ],
    "the same two nodes joined by two ways and a detour": [
        (1, [1, 2], {"highway": "residential"}),
        (2, [1, 2], {"highway": "service"}),
        (3, [1, 3, 4, 2], {"highway": "footway"}),
    ],
    "an isolated node and a one-node way": [
        (1, [1, 2], {"highway": "residential"}),
        (2, [3, 3], {"highway": "residential"}),
    ],
}


@pytest.mark.parametrize("name", sorted(_HAND))
def test_simplify_gives_what_osmnx_gives_on_the_awkward_cases(name: str) -> None:
    ways = _HAND[name]
    nodes = used_nodes(grid(8), ways)
    result = _simplified(nodes, ways)
    assert result is not None, "OSMnx refused a case written to be simple"
    mine, expected = result
    _same_graph(mine, expected)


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


def test_a_simplified_length_is_the_sum_of_numpy_floats_in_path_order() -> None:
    """OSMnx sums ``np.float64`` values with the builtin ``sum``: plain additions. On
    Python floats ``sum`` is compensated since 3.12, which would change the bits."""
    nodes = grid(8)
    ways: list[Way] = [(1, [1, 2, 3, 4, 5, 6, 7], {"highway": "residential"})]
    mine, expected = _simplified(used_nodes(nodes, ways), ways) or (None, None)
    assert mine is not None
    assert all(type(d["length"]) is np.float64 for _, _, d in expected.edges(data=True))
    assert fold_edges(mine) == osmnx_edges(expected)


# ---------------------------------------------------------------------- components
@_PROPERTY
@given(ways=ways_strategy(max_node=12))
def test_largest_component_gives_what_osmnx_gives(
    ways: list[tuple[list[int], dict[str, str]]],
) -> None:
    listing = listed(ways)
    graph, directed = both(used_nodes(grid(12), listing), listing)
    expected = ox.truncate.largest_component(directed, strongly=False)
    kept = len(expected)
    try:
        mine = largest_component(graph, "test")
    except FoldUnsupported as caught:
        assert caught.error_code == "columnar_fold_set_order"
        assert 2 * kept < len(directed), "refused although networkx keeps the order"
        return
    assert 2 * kept >= len(directed) or kept == len(directed)
    _same_graph(mine, expected)


def test_a_component_under_half_the_nodes_is_handed_back_to_osmnx() -> None:
    ways: list[Way] = [
        (1, [1, 2], {"highway": "residential"}),
        (2, [3, 4, 5], {"highway": "residential"}),
        (3, [6, 7, 8, 9], {"highway": "residential"}),
    ]
    graph, _ = both(used_nodes(grid(10), ways), ways)
    with pytest.raises(FoldUnsupported) as caught:
        largest_component(graph, "guarded")
    assert caught.value.error_code == "columnar_fold_set_order"


def test_equal_components_keep_the_first_in_node_order() -> None:
    ways: list[Way] = [
        (1, [1, 2, 3], {"highway": "residential"}),
        (2, [4, 5, 6], {"highway": "residential"}),
    ]
    graph, directed = both(used_nodes(grid(8), ways), ways)
    _same_graph(largest_component(graph, "x"), ox.truncate.largest_component(directed))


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
    try:
        mine = keep_components(graph, minimum)
    except FoldUnsupported:
        assert 2 * len(kept_nodes) < len(directed)
        return
    _same_graph(mine, expected)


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


def test_a_street_between_nodes_with_nothing_between_them_has_no_geometry() -> None:
    ways: list[Way] = [(1, [1, 2], {"highway": "residential"})]
    graph, directed = both(used_nodes(grid(4), ways), ways)
    folded = fold(simplify(graph))
    assert folded.path.tolist() == [-1]
    assert osmnx_edges(directed.to_undirected())[(1, 2, 0)][3] is None


def test_subgraph_keeps_the_order() -> None:
    ways: list[Way] = [(1, [1, 2, 3, 4], {"highway": "residential"})]
    graph, directed = both(used_nodes(grid(6), ways), ways)
    keep = np.array([True, False, True, True])
    removed = directed.copy()
    removed.remove_nodes_from([2])
    _same_graph(subgraph(graph, keep), removed)


# ------------------------------------------------------------------ a real city
def test_the_stages_chain_to_what_the_osmnx_build_gives_on_a_real_city(
    tmp_path: Path,
) -> None:
    """Las Palmas' bundled extract: every OSMnx step of ``_build_osmnx_graph`` up to the
    fold and the prune, against the stages in order."""
    from ghsci.loaders.builtins.network_profiles import NETWORK_PROFILES
    from ghsci.loaders.builtins.osm_network_extract import extract_network_xml
    from ghsci.spatial.columnar_fold import build_arcs
    from ghsci.storage.duckdb.osm_network import DuckDbOsmPbfNetworkReader
    from ghsci.storage.interfaces.osm_network import OsmNetworkReadSpec, OsmTagExclusion

    pbf = (
        Path(__file__).parents[2] / "src/ghsci/loaders/data/las_palmas_osm_20230221.pbf"
    )
    bounds = (-15.47, 28.10, -15.40, 28.15)
    guarded = shapely.box(*bounds)
    region = shapely.box(-15.465, 28.105, -15.405, 28.145)
    profile = NETWORK_PROFILES["ghsci_pedestrian"]
    xml, _ = extract_network_xml(
        source_pbf=pbf,
        required_bounds=bounds,
        profile=profile,
        work_dir=tmp_path / "xml",
    )
    saved = (list(ox.settings.useful_tags_node), list(ox.settings.useful_tags_way))
    ox.settings.useful_tags_node = list(profile.useful_node_tags)
    ox.settings.useful_tags_way = list(profile.useful_way_tags)
    try:
        g = ox.graph.graph_from_xml(
            xml, bidirectional=False, simplify=False, retain_all=True
        )
    finally:
        ox.settings.useful_tags_node, ox.settings.useful_tags_way = saved
    g = ox.truncate.truncate_graph_polygon(g, guarded, truncate_by_edge=False)
    g = ox.truncate.largest_component(g, strongly=False)
    g = ox.simplification.simplify_graph(g)
    streets = ox.stats.count_streets_per_node(g, nodes=None)
    g = ox.truncate.truncate_graph_polygon(g, region, truncate_by_edge=False)
    g = ox.truncate.largest_component(g, strongly=False)
    undirected = g.to_undirected()
    expected_counts = prune_short_dangles(undirected, 15.0)

    spec = OsmNetworkReadSpec(
        profile.required_tags,
        tuple(OsmTagExclusion(r.key, r.pattern) for r in profile.exclusions),
        False,
    )
    tables = DuckDbOsmPbfNetworkReader(temp_parent=tmp_path / "spill").read_ways(
        pbf_path=pbf, bounds=bounds, spec=spec
    )
    mine = build_arcs(tables)
    mine = truncate_to_polygon(mine, guarded)
    mine = largest_component(mine, "guarded")
    mine = simplify(mine)
    counts = count_streets(mine)
    mine_streets = dict(zip(mine.node_id.tolist(), counts.tolist(), strict=True))
    mine = truncate_to_polygon(mine, region)
    mine = largest_component(mine, "region")
    folded = fold(mine)
    kept, keep_node, edges_pruned, nodes_pruned = prune(folded, mine.nodes, 15.0)

    assert (edges_pruned, nodes_pruned) == expected_counts
    assert folded.merged_distinct_ways == merged_distinct_ways(g)
    assert mine.node_id[keep_node].tolist() == list(undirected.nodes)
    assert without_ways(folded_streets(kept, mine)) == without_ways(
        osmnx_edges(undirected)
    )
    assert {n: mine_streets[n] for n in undirected.nodes} == {
        n: streets[n] for n in undirected.nodes
    }
    assert kept.streets > 5_000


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
    kernel answers it as OSMnx does: with the node, so the build is handed back."""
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
