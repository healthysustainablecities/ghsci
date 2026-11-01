"""OSMnx and networkx as the oracle of the columnar fold's tests.

The engine (``ghsci.spatial.columnar_fold``) has to give, bit for bit, what OSMnx and
networkx give. These helpers build the same small network both ways, from nodes and
ways written out here, and reduce each result to the facts that are compared: the
edges by ``(u, v, key)`` with their length, way kind, ways and geometry.
"""

from __future__ import annotations

from typing import Any

import numpy as np
from osmnx.graph import _create_graph

from ghsci.spatial.columnar_fold import (
    NO_PATH,
    ONEWAY_VALUES,
    REVERSED_ONEWAY_VALUES,
    FoldedStreets,
    FoldGraph,
    build_arcs,
)
from ghsci.spatial.columnar_network import ColumnarNetworkBuildError  # noqa: F401
from ghsci.storage.interfaces.osm_network import OsmNetworkReadStats, RawWayTables

Node = tuple[int, float, float]
Way = tuple[int, list[int], dict[str, str]]

_STATS = OsmNetworkReadStats(0, 0, 0, 0, 0, 0)


def grid(count: int, width: int = 4) -> list[Node]:
    """``count`` nodes on a small grid, with the seven decimals OSM and the XML OSMnx
    reads have."""
    return [
        (
            i,
            round(-15.40 + 0.0013 * (i % width), 7),
            round(28.10 + 0.0009 * (i // width), 7),
        )
        for i in range(1, count + 1)
    ]


def tables_from(nodes: list[Node], ways: list[Way]) -> RawWayTables:
    """The reader's arrays for these nodes and ways, built here from the tags."""
    nodes = sorted(nodes)
    ways = sorted(ways)
    kinds = sorted({tags["highway"] for _, _, tags in ways})
    ref_way: list[int] = []
    ref_node: list[int] = []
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
            ],
            dtype=bool,
        ),
        way_reversed=np.array(
            [tags.get("oneway") in REVERSED_ONEWAY_VALUES for _, _, tags in ways],
            dtype=bool,
        ),
        way_highway=np.array(
            [kinds.index(tags["highway"]) for _, _, tags in ways], dtype=np.int32
        ),
        highway_values=tuple(kinds),
        ref_way=np.array(ref_way, dtype=np.int32),
        ref_node=np.array(ref_node, dtype=np.int64),
        stats=_STATS,
    )


def osmnx_graph(nodes: list[Node], ways: list[Way]) -> Any:
    """OSMnx's directed graph for the same elements: nodes then ways, each by id."""
    elements: list[dict[str, Any]] = [
        {"type": "node", "id": n, "lon": x, "lat": y} for n, x, y in sorted(nodes)
    ]
    elements += [
        {"type": "way", "id": w, "nodes": list(refs), "tags": dict(tags)}
        for w, refs, tags in sorted(ways)
    ]
    return _create_graph([{"elements": elements}], False)


def both(nodes: list[Node], ways: list[Way]) -> tuple[FoldGraph, Any]:
    return build_arcs(tables_from(nodes, ways)), osmnx_graph(nodes, ways)


def used_nodes(nodes: list[Node], ways: list[Way]) -> list[Node]:
    used = {n for _, refs, _ in ways for n in refs}
    return [node for node in nodes if node[0] in used]


def _kind(value: Any) -> str:
    items = value if isinstance(value, list) else [value]
    return "|".join(sorted({str(item) for item in items}))


def _members(value: Any) -> frozenset[int]:
    return frozenset(value if isinstance(value, list) else [value])


def _coords(line: Any) -> tuple[tuple[float, float], ...] | None:
    return None if line is None else tuple((float(x), float(y)) for x, y in line.coords)


def osmnx_edges(graph: Any) -> dict[tuple[int, int, int], tuple[Any, ...]]:
    """A directed graph's edges: ``(u, v, key)`` to length, way kind, ways, geometry."""
    return {
        (u, v, k): (
            data["length"],
            _kind(data["highway"]),
            _members(data["osmid"]),
            _coords(data.get("geometry")),
        )
        for u, v, k, data in graph.edges(keys=True, data=True)
    }


def fold_edges(graph: FoldGraph) -> dict[tuple[int, int, int], tuple[Any, ...]]:
    ids = graph.node_id
    facts: dict[tuple[int, int, int], tuple[Any, ...]] = {}
    for i in range(graph.arcs):
        way = int(graph.way[i])
        members = frozenset({way}) if way >= 0 else frozenset(graph.way_sets[-1 - way])
        path = int(graph.path[i])
        coords = None
        if path != NO_PATH:
            lo, hi = int(graph.path_ptr[path]), int(graph.path_ptr[path + 1])
            coords = tuple(
                zip(
                    graph.path_lon[lo:hi].tolist(),
                    graph.path_lat[lo:hi].tolist(),
                    strict=True,
                )
            )
        key = (int(ids[graph.u[i]]), int(ids[graph.v[i]]), int(graph.key[i]))
        assert key not in facts, f"two arcs on {key}"
        facts[key] = (
            float(graph.length[i]),
            graph.highway_values[graph.highway[i]],
            members,
            coords,
        )
    return facts


def osmnx_streets(graph: Any) -> dict[tuple[int, int, int], tuple[Any, ...]]:
    """An undirected graph's edges, reported from the earlier node as networkx does."""
    return osmnx_edges(graph)


def folded_streets(
    folded: FoldedStreets, graph: FoldGraph
) -> dict[tuple[int, int, int], tuple[Any, ...]]:
    ids = graph.node_id
    facts: dict[tuple[int, int, int], tuple[Any, ...]] = {}
    for i in range(folded.streets):
        path = int(folded.path[i])
        coords = None
        if path != NO_PATH:
            lo, hi = int(graph.path_ptr[path]), int(graph.path_ptr[path + 1])
            coords = tuple(
                zip(
                    graph.path_lon[lo:hi].tolist(),
                    graph.path_lat[lo:hi].tolist(),
                    strict=True,
                )
            )
        key = (int(ids[folded.a[i]]), int(ids[folded.b[i]]), int(folded.key[i]))
        assert key not in facts
        facts[key] = (
            float(folded.length[i]),
            graph.highway_values[folded.highway[i]],
            None,
            coords,
        )
    return facts


def without_ways(facts: dict[Any, tuple[Any, ...]]) -> dict[Any, tuple[Any, ...]]:
    """Edge facts with the ways blanked: a folded edge keeps the last arc's, and the
    comparison with networkx's ``osmid`` is made by ``merged_distinct_ways``."""
    return {k: (v[0], v[1], None, v[3]) for k, v in facts.items()}


def ways_strategy(max_node: int = 10, max_ways: int = 8, min_ways: int = 1) -> Any:
    """Hypothesis: a handful of ways over a few nodes, with the tags that decide
    direction, so that chains, rings, parallel streets and one-way mixes turn up."""
    from hypothesis import strategies as st

    tags = st.fixed_dictionaries(
        {"highway": st.sampled_from(["residential", "service", "footway", "path"])},
        optional={
            "oneway": st.sampled_from(
                ["yes", "no", "-1", "reverse", "T", "F", "true", "1", "0"]
            ),
            "junction": st.sampled_from(["roundabout", "circular"]),
        },
    )
    return st.lists(
        st.tuples(st.lists(st.integers(1, max_node), min_size=2, max_size=8), tags),
        min_size=min_ways,
        max_size=max_ways,
    )


def listed(ways: list[tuple[list[int], dict[str, str]]]) -> list[Way]:
    return [(100 + i, refs, tags) for i, (refs, tags) in enumerate(ways)]


AWKWARD_WAYS: dict[str, list[Way]] = {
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


# ----------------------------------------------------------- the whole build, both ways
def osmnx_build(
    pbf: Any,
    region: Any,
    work: Any,
    *,
    target_crs: str = "EPSG:32628",
    simplify: bool = True,
    retain_all: bool = False,
    connection_threshold: int | None = None,
    dangle_prune_m: float | None = 15.0,
) -> tuple[Any, Any, dict[str, int]]:
    """The OSMnx build the fold stands for, run on ``pbf`` as the loader runs it, with
    the tables the artifact is written from."""
    from ghsci.loaders.builtins import network as net
    from ghsci.spatial.network_io import write_network_parquet

    params = net.NetworkLoaderParams(
        feature_type_id="network",
        builder_backend="legacy_osmnx_xml",
        apply_osmnx_simplify=simplify,
        retain_all=retain_all,
        connection_threshold=connection_threshold,
        target_crs=target_crs,
        legacy_fold=net.LegacyFoldSpec(dangle_prune_m=dangle_prune_m),
    )
    report: dict[str, int] = {}
    graph, _ = net.NetworkLoader()._build_graph(  # noqa: SLF001
        pbf_path=pbf,
        region_polygon=region,
        params=params,
        target_crs=target_crs,
        work_dir=work,
        source_metadata=net.PbfMetadata(
            bounds=(-180.0, -90.0, 180.0, 90.0), replication_timestamp=None
        ),
        fold_report=report,
    )
    nodes, edges = write_network_parquet(
        graph, work / "nodes.parquet", work / "edges.parquet", highway=True
    )
    return nodes, edges, report


def columnar_build(
    pbf: Any,
    region: Any,
    work: Any,
    *,
    target_crs: str = "EPSG:32628",
    simplify: bool = True,
    retain_all: bool = False,
    connection_threshold: int | None = None,
    dangle_prune_m: float | None = 15.0,
) -> Any:
    """The columnar engine on the same inputs."""
    from ghsci.loaders.builtins import network as net
    from ghsci.loaders.builtins.network_profiles import NETWORK_PROFILES
    from ghsci.spatial.columnar_fold_build import (
        ColumnarFoldOptions,
        build_columnar_fold,
    )
    from ghsci.storage.duckdb.osm_network import DuckDbOsmPbfNetworkReader
    from ghsci.storage.interfaces.osm_network import (
        OsmNetworkReadSpec,
        OsmTagExclusion,
    )

    profile = NETWORK_PROFILES["ghsci_pedestrian"]
    spec = OsmNetworkReadSpec(
        profile.required_tags,
        tuple(OsmTagExclusion(r.key, r.pattern) for r in profile.exclusions),
        False,
    )
    return build_columnar_fold(
        reader=DuckDbOsmPbfNetworkReader(temp_parent=work / "spill"),
        pbf_path=pbf,
        region_polygon=region,
        guarded_polygon=net._guard_polygon(region),  # noqa: SLF001
        read_spec=spec,
        target_crs=target_crs,
        options=ColumnarFoldOptions(
            simplify=simplify,
            retain_all=retain_all,
            connection_threshold=connection_threshold,
            dangle_prune_m=dangle_prune_m,
        ),
    )


def write_pbf(path: Any, nodes: list[Node], ways: list[Way]) -> None:
    import osmium

    with osmium.SimpleWriter(str(path), overwrite=True) as writer:
        for node_id, lon, lat in nodes:
            writer.add_node(osmium.osm.mutable.Node(id=node_id, location=(lon, lat)))
        for way_id, refs, tags in ways:
            writer.add_way(osmium.osm.mutable.Way(id=way_id, nodes=refs, tags=tags))
