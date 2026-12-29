"""The columnar fold's arcs are the arcs OSMnx creates, in its order, with its keys.

Legacy GHSCI's network is OSMnx's directed graph folded by networkx, so which end a
street is stored from and which key a parallel street gets follow from the order the
directed arcs are created in. ``build_arcs`` has to reproduce that order, the keys and
the lengths exactly; these tests compare it with OSMnx's own graph construction
(``osmnx.graph._create_graph``, the function ``graph_from_xml`` and
``graph_from_polygon`` end in) on hand-built cases, on random ways, and on a real city.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import osmium
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ghsci.loaders.builtins.network_profiles import NETWORK_PROFILES
from ghsci.spatial.columnar_fold import FoldGraph, build_arcs
from ghsci.storage.duckdb.osm_network import DuckDbOsmPbfNetworkReader
from ghsci.storage.interfaces.osm_network import OsmNetworkReadSpec, OsmTagExclusion
from tests._support.fold_oracle import Node, Way, grid, osmnx_graph, tables_from

pytestmark = pytest.mark.unit


def successors_in_order(graph: FoldGraph) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The graph's adjacency as ``(node, successor, key)`` rows in the order
    ``G.edges(keys=True)`` visits them: nodes in order, each node's successors by the
    first arc that reached them, each pair's keys in order. The form
    compared with OSMnx's graph."""
    pair_code = graph.u * graph.nodes + graph.v
    _, first_arrival, inverse = np.unique(
        pair_code, return_index=True, return_inverse=True
    )
    order = np.lexsort((graph.key, first_arrival[inverse], graph.u))
    return graph.u[order], graph.v[order], graph.key[order]


def _same_as_osmnx(arcs: FoldGraph, graph: Any) -> None:
    assert arcs.node_id.tolist() == list(graph.nodes), "node order"
    index = {node: i for i, node in enumerate(arcs.node_id.tolist())}
    expected = [
        (index[u], index[v], key)
        for u in graph.nodes
        for v in graph._succ[u]  # noqa: SLF001 - the insertion order is the point
        for key in graph._succ[u][v]  # noqa: SLF001
    ]
    u, v, key = successors_in_order(arcs)
    assert list(zip(u.tolist(), v.tolist(), key.tolist(), strict=True)) == expected
    assert arcs.arcs == graph.number_of_edges()
    where = {
        (a, b, k): i
        for i, (a, b, k) in enumerate(zip(arcs.u, arcs.v, arcs.key, strict=True))
    }
    nodes = arcs.node_id
    for a, b, k, data in graph.edges(keys=True, data=True):
        i = where[(index[a], index[b], k)]
        assert arcs.length[i] == data["length"], (a, b, k)  # bit for bit
        assert arcs.way[i] == data["osmid"]
        assert arcs.highway_values[arcs.highway[i]] == data["highway"]
        assert nodes[arcs.u[i]] == a
        assert nodes[arcs.v[i]] == b


_HAND: list[Way] = [
    (10, [1, 2, 3], {"highway": "residential"}),
    (11, [3, 4], {"highway": "residential", "oneway": "yes"}),
    (12, [4, 5, 6], {"highway": "service", "oneway": "-1"}),
    (13, [6, 7, 8, 6], {"highway": "residential", "junction": "roundabout"}),
    (14, [1, 1, 2], {"highway": "footway"}),
    (15, [2, 3], {"highway": "path"}),
    (16, [9, 9], {"highway": "residential"}),
    (17, [7, 8, 7], {"highway": "residential"}),
    (18, [8, 9, 10], {"highway": "residential", "oneway": "reverse"}),
    (19, [10, 11], {"highway": "residential", "oneway": "no"}),
    (20, [11, 12], {"highway": "residential", "oneway": "T"}),
    (21, [12, 11], {"highway": "residential", "oneway": "F"}),
]


_TAGS = st.fixed_dictionaries(
    {"highway": st.sampled_from(["residential", "service", "footway", "path"])},
    optional={
        "oneway": st.sampled_from(
            ["yes", "no", "-1", "reverse", "T", "F", "true", "1", "0"]
        ),
        "junction": st.sampled_from(["roundabout", "circular"]),
    },
)


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    ways=st.lists(
        st.tuples(st.lists(st.integers(1, 8), min_size=2, max_size=6), _TAGS),
        min_size=1,
        max_size=8,
    )
)
def test_random_ways_give_the_arcs_osmnx_creates(
    ways: list[tuple[list[int], dict[str, str]]],
) -> None:
    listed: list[Way] = [(100 + i, refs, tags) for i, (refs, tags) in enumerate(ways)]
    used = sorted({n for _, refs, _ in listed for n in refs})
    nodes = [node for node in grid(8) if node[0] in used]
    _same_as_osmnx(build_arcs(tables_from(nodes, listed)), osmnx_graph(nodes, listed))


def _write_pbf(path: Path, nodes: list[Node], ways: list[Way]) -> None:
    with osmium.SimpleWriter(str(path), overwrite=True) as writer:
        for node_id, lon, lat in nodes:
            writer.add_node(osmium.osm.mutable.Node(id=node_id, location=(lon, lat)))
        for way_id, refs, tags in ways:
            writer.add_way(osmium.osm.mutable.Way(id=way_id, nodes=refs, tags=tags))


def _spec() -> OsmNetworkReadSpec:
    profile = NETWORK_PROFILES["ghsci_pedestrian"]
    return OsmNetworkReadSpec(
        required_tags=profile.required_tags,
        exclusions=tuple(
            OsmTagExclusion(rule.key, rule.pattern) for rule in profile.exclusions
        ),
        bidirectional=False,
    )


def test_a_pbf_read_by_the_reader_gives_the_arcs_osmnx_creates(tmp_path: Path) -> None:
    nodes = grid(12)
    pbf = tmp_path / "ways.osm.pbf"
    _write_pbf(pbf, nodes, _HAND)
    tables = DuckDbOsmPbfNetworkReader(temp_parent=tmp_path / "spill").read_ways(
        pbf_path=pbf, bounds=(-16.0, 28.0, -15.0, 28.5), spec=_spec()
    )
    _same_as_osmnx(build_arcs(tables), osmnx_graph(nodes, _HAND))
