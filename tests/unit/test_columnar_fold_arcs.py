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
import osmnx as ox
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from osmnx.graph import _create_graph

from ghsci.loaders.builtins.network_profiles import NETWORK_PROFILES
from ghsci.loaders.builtins.osm_network_extract import extract_network_xml
from ghsci.spatial.columnar_fold import (
    ONEWAY_VALUES,
    REVERSED_ONEWAY_VALUES,
    DirectedArcs,
    build_arcs,
    successors_in_order,
)
from ghsci.storage.duckdb.osm_network import DuckDbOsmPbfNetworkReader
from ghsci.storage.interfaces.osm_network import (
    OsmNetworkReadSpec,
    OsmNetworkReadStats,
    OsmTagExclusion,
    RawWayTables,
)

pytestmark = pytest.mark.unit

Node = tuple[int, float, float]
Way = tuple[int, list[int], dict[str, str]]

_STATS = OsmNetworkReadStats(0, 0, 0, 0, 0, 0)


def _tables(nodes: list[Node], ways: list[Way]) -> RawWayTables:
    """The reader's arrays for these nodes and ways, built here from the tags."""
    nodes = sorted(nodes)
    ways = sorted(ways)
    kinds = sorted({tags["highway"] for _, _, tags in ways})
    ref_way, ref_node = [], []
    for index, (_, refs, _) in enumerate(ways):
        ref_way += [index] * len(refs)
        ref_node += refs
    return RawWayTables(
        node_id=np.array([n for n, _, _ in nodes], dtype=np.int64),
        lon=np.array([x for _, x, _ in nodes], dtype=np.float64),
        lat=np.array([y for _, _, y in nodes], dtype=np.float64),
        way_id=np.array([w for w, _, _ in ways], dtype=np.int64),
        way_oneway=np.array(
            [
                tags.get("oneway") in ONEWAY_VALUES
                or tags.get("junction") == "roundabout"
                for _, _, tags in ways
            ]
        ),
        way_reversed=np.array(
            [tags.get("oneway") in REVERSED_ONEWAY_VALUES for _, _, tags in ways]
        ),
        way_highway=np.array(
            [kinds.index(tags["highway"]) for _, _, tags in ways], dtype=np.int32
        ),
        highway_values=tuple(kinds),
        ref_way=np.array(ref_way, dtype=np.int32),
        ref_node=np.array(ref_node, dtype=np.int64),
        stats=_STATS,
    )


def _osmnx_graph(nodes: list[Node], ways: list[Way]) -> Any:
    """OSMnx's directed graph for the same elements: nodes then ways, each by id."""
    elements: list[dict[str, Any]] = [
        {"type": "node", "id": n, "lon": x, "lat": y} for n, x, y in sorted(nodes)
    ]
    elements += [
        {"type": "way", "id": w, "nodes": list(refs), "tags": dict(tags)}
        for w, refs, tags in sorted(ways)
    ]
    return _create_graph([{"elements": elements}], False)


def _same_as_osmnx(arcs: DirectedArcs, graph: Any) -> None:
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


def _grid(count: int) -> list[Node]:
    # seven decimals, as OSM and the XML OSMnx reads have them
    return [
        (i, round(-15.40 + 0.0013 * (i % 4), 7), round(28.10 + 0.0009 * (i // 4), 7))
        for i in range(1, count + 1)
    ]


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


def test_the_hand_built_ways_give_the_arcs_osmnx_creates() -> None:
    nodes = _grid(12)
    _same_as_osmnx(build_arcs(_tables(nodes, _HAND)), _osmnx_graph(nodes, _HAND))


def test_a_reversed_one_way_is_walked_from_its_last_pair() -> None:
    nodes = _grid(6)
    ways: list[Way] = [(1, [1, 2, 3, 4], {"highway": "residential", "oneway": "-1"})]
    arcs = build_arcs(_tables(nodes, ways))
    assert list(zip(arcs.u.tolist(), arcs.v.tolist(), strict=True)) == [
        (3, 2),
        (2, 1),
        (1, 0),
    ]


def test_a_two_way_street_lists_its_pairs_forward_and_then_back() -> None:
    nodes = _grid(6)
    ways: list[Way] = [(1, [1, 2, 3], {"highway": "residential"})]
    arcs = build_arcs(_tables(nodes, ways))
    assert list(zip(arcs.u.tolist(), arcs.v.tolist(), strict=True)) == [
        (0, 1),
        (1, 2),
        (1, 0),
        (2, 1),
    ]


def test_parallel_ways_get_the_next_key_of_the_pair() -> None:
    nodes = _grid(4)
    ways: list[Way] = [
        (1, [1, 2], {"highway": "residential"}),
        (2, [1, 2], {"highway": "residential"}),
        (3, [2, 1], {"highway": "residential", "oneway": "yes"}),
    ]
    arcs = build_arcs(_tables(nodes, ways))
    keys = {(int(a), int(b)): [] for a, b in zip(arcs.u, arcs.v, strict=True)}
    for a, b, k in zip(arcs.u, arcs.v, arcs.key, strict=True):
        keys[(int(a), int(b))].append(int(k))
    assert keys == {(0, 1): [0, 1], (1, 0): [0, 1, 2]}


def test_a_way_with_one_distinct_node_makes_no_arc() -> None:
    nodes = _grid(3)
    arcs = build_arcs(_tables(nodes, [(1, [2, 2], {"highway": "residential"})]))
    assert arcs.arcs == 0
    assert arcs.node_id.tolist() == [1, 2, 3]


def test_the_lengths_are_the_vector_call_over_the_arcs() -> None:
    nodes = _grid(8)
    arcs = build_arcs(_tables(nodes, _HAND[:6]))
    again = ox.distance.great_circle(
        arcs.lat[arcs.u], arcs.lon[arcs.u], arcs.lat[arcs.v], arcs.lon[arcs.v]
    )
    assert np.array_equal(arcs.length, again)
    assert (
        type(arcs.length[0]) is np.float64
    )  # the sum of OSMnx's simplify relies on it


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
    nodes = [node for node in _grid(8) if node[0] in used]
    _same_as_osmnx(build_arcs(_tables(nodes, listed)), _osmnx_graph(nodes, listed))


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
    nodes = _grid(12)
    pbf = tmp_path / "ways.osm.pbf"
    _write_pbf(pbf, nodes, _HAND)
    tables = DuckDbOsmPbfNetworkReader(temp_parent=tmp_path / "spill").read_ways(
        pbf_path=pbf, bounds=(-16.0, 28.0, -15.0, 28.5), spec=_spec()
    )
    _same_as_osmnx(build_arcs(tables), _osmnx_graph(nodes, _HAND))


def test_a_real_city_gives_the_arcs_osmnx_creates(tmp_path: Path) -> None:
    """Las Palmas' bundled extract, inside the area its clipped edges leave whole."""
    pbf = (
        Path(__file__).parents[2] / "src/ghsci/loaders/data/las_palmas_osm_20230221.pbf"
    )
    bounds = (-15.47, 28.10, -15.40, 28.15)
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
        graph = ox.graph.graph_from_xml(
            xml, bidirectional=False, simplify=False, retain_all=True
        )
    finally:
        ox.settings.useful_tags_node, ox.settings.useful_tags_way = saved
    tables = DuckDbOsmPbfNetworkReader(temp_parent=tmp_path / "spill").read_ways(
        pbf_path=pbf, bounds=bounds, spec=_spec()
    )
    arcs = build_arcs(tables)
    assert arcs.arcs > 10_000
    _same_as_osmnx(arcs, graph)
