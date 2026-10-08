"""Tier 2 — building the street network the way legacy GHSCI does.

Legacy reads the network as a directed OSMnx graph, folds it into an undirected one
with networkx's ``to_undirected`` and drops short dead ends (``_03``). The fold keeps
one edge per street, in the direction networkx last visited it, and sample points
start at an edge's first vertex, so the direction decides where they sit. These tests
pin what that build does on small networks whose answer can be read off, that it
equals legacy's own prune on random graphs, and that the real Las Palmas result does
not move; the match with legacy's tables is a parity-workspace gate, not a unit test.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest import mock
from uuid import uuid4

import networkx as nx
import numpy as np
import pandas as pd
import pytest
import shapely
import shapely.geometry as sg

import ghsci
from ghsci.loaders.builtins import network as network_module
from ghsci.loaders.builtins._legacy_network import (
    legacy_network_sha256,
    legacy_single_overpass_request,
    merged_distinct_ways,
    prune_short_dangles,
)
from ghsci.loaders.builtins.network import (
    LEGACY_FOLD_BACKEND,
    NetworkLoader,
    NetworkLoaderParams,
)
from ghsci.loaders.builtins.network_profiles import resolve_profile
from ghsci.loaders.builtins.osm_network_extract import (
    NetworkExtractionError,
    extract_network_xml,
)
from ghsci.spatial.network_io import highway_text, write_network_parquet
from tests.unit.test_network_identity_pins import (
    _META_KEYS_COMMON,
    _SENTINEL_KEYS_COMMON,
)
from tests.unit.test_network_loader import (
    _make_ctx,
    _make_osm_upstream,
    _make_region_upstream,
    _net_params,
    patched_loader,  # noqa: F401  (fixture, used by name below)
)
from tests.unit.test_osm_network_extract import _write_pbf

_FIXTURES = Path(__file__).parent / "fixtures" / "legacy_network"
_BUNDLED_PBF = (
    Path(__file__).parents[2] / "src/ghsci/loaders/data/las_palmas_osm_20230221.pbf"
)
_REGENERATE = os.environ.get("GHSCI_REGENERATE_PARITY") == "1"
_CRS = "EPSG:32631"  # the UTM zone of the synthetic networks near (0.1 E, 0.1 N)
_REGION = sg.box(0.095, 0.095, 0.115, 0.105)


# ---------------------------------------------------------------------------
# The dead-end prune is legacy's, on any graph
# ---------------------------------------------------------------------------


def _graph(case: dict[str, Any]) -> nx.MultiGraph:
    g = nx.MultiGraph()
    g.add_nodes_from(case["nodes"])
    for u, v, key, length in case["edges"]:
        g.add_edge(u, v, key=key, **({} if length is None else {"length": length}))
    return g


def _encode(g: nx.MultiGraph) -> dict[str, Any]:
    return {
        "nodes": sorted(g.nodes),
        "edges": sorted(
            [u, v, k, d.get("length")] for u, v, k, d in g.edges(keys=True, data=True)
        ),
    }


@pytest.mark.unit
def test_the_prune_does_to_random_graphs_what_legacys_own_function_did() -> None:
    """The cases were produced by running legacy's ``prune_short_dangles``, taken out
    of the read-only legacy clone by AST (never imported), on seeded random
    multigraphs: loops, parallel edges, missing lengths, lengths either side of the
    threshold, stubs and two-stub chains."""
    golden = json.loads((_FIXTURES / "prune_short_dangles_cases.json").read_text())
    assert golden["provenance"]["legacy_commit"].startswith("08f9614e")
    assert len(golden["cases"]) == 60
    assert sum(c["edges_removed"] for c in golden["cases"]) > 100  # not vacuous
    for case in golden["cases"]:
        g = _graph(case["before"])
        removed = prune_short_dangles(g, case["threshold_m"])
        assert removed == (case["edges_removed"], case["nodes_removed"])
        assert _encode(g) == case["after"]


@pytest.mark.unit
def test_the_prune_drops_only_strictly_shorter_leaf_edges_in_one_pass() -> None:
    g = nx.MultiGraph()
    # hub 0 with five neighbours: a 14.9 m leaf (goes), a 15.0 m leaf (stays: not
    # shorter), a 10 m edge to a node that has onward edges (stays: no dead end), and
    # a two-stub chain 0-4-5 of 10 m + 10 m (only the leaf stub goes: one pass)
    g.add_edge(0, 1, length=14.9)
    g.add_edge(0, 2, length=15.0)
    g.add_edge(0, 3, length=10.0)
    g.add_edge(3, 8, length=100.0)
    g.add_edge(3, 9, length=100.0)
    g.add_edge(0, 4, length=10.0)
    g.add_edge(4, 5, length=10.0)
    assert prune_short_dangles(g, 15.0) == (2, 2)
    assert sorted(g.nodes) == [0, 2, 3, 4, 8, 9]
    assert g.has_edge(0, 4) and g.degree(4) == 1  # the chain's inner stub survives


@pytest.mark.unit
def test_a_missing_length_is_never_short_and_a_lone_short_edge_takes_both_ends() -> (
    None
):
    g = nx.MultiGraph()
    g.add_edge(0, 1)  # no length: kept
    g.add_edge(2, 3, length=1.0)  # both ends are dead ends: gone, with both nodes
    assert prune_short_dangles(g, 15.0) == (1, 2)
    assert sorted(g.nodes) == [0, 1]


@pytest.mark.unit
def test_a_loop_counts_twice_towards_its_nodes_degree() -> None:
    g = nx.MultiGraph()
    g.add_edge(0, 0, length=5.0)  # degree 2, not 1: kept
    g.add_edge(0, 1, length=5.0)  # node 1 is a dead end and the edge is short: goes
    assert prune_short_dangles(g, 15.0) == (1, 1)
    assert g.has_edge(0, 0)


# ---------------------------------------------------------------------------
# Counting what the fold loses
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_only_opposite_arcs_from_different_ways_are_a_lost_street() -> None:
    g = nx.MultiDiGraph()
    g.add_edge(1, 2, key=0, osmid=10)
    g.add_edge(2, 1, key=0, osmid=10)  # one two-way street: not lost
    g.add_edge(3, 4, key=0, osmid=20)
    g.add_edge(4, 3, key=0, osmid=21)  # two ways meeting on one key: one is lost
    g.add_edge(5, 6, key=0, osmid=30)
    g.add_edge(6, 5, key=1, osmid=31)  # another key: parallel edges, both kept
    g.add_edge(7, 8, key=0, osmid=[40, 41])
    g.add_edge(8, 7, key=0, osmid=[41, 40])  # the same ways in another order
    assert merged_distinct_ways(g) == 1


# ---------------------------------------------------------------------------
# When legacy could have fetched the data in one request
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_a_city_is_one_overpass_request_and_a_country_sized_polygon_is_not() -> None:
    assert legacy_single_overpass_request(sg.box(12.0, 44.0, 12.3, 44.2))
    assert not legacy_single_overpass_request(sg.box(11.0, 43.0, 13.0, 45.0))


@pytest.mark.unit
def test_several_small_parts_are_judged_by_their_convex_hull() -> None:
    def strip(
        lon: float,
    ) -> sg.Polygon:  # 0.8 km wide, 111 km tall: ~88 km2 on its own
        return sg.box(lon, 44.0, lon + 0.01, 45.0)

    assert legacy_single_overpass_request(strip(12.0))
    far = sg.MultiPolygon([strip(12.0), strip(14.0)])  # the hull spans ~17,800 km2
    assert not legacy_single_overpass_request(far)
    near = sg.MultiPolygon([strip(12.0), strip(12.1)])  # the hull spans ~970 km2
    assert legacy_single_overpass_request(near)


# ---------------------------------------------------------------------------
# The way kind
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("residential", "residential"),
        (["service", "residential", "service"], "residential|service"),
        (("b", "a"), "a|b"),
        (None, None),
        (float("nan"), None),
    ],
)
def test_the_way_kind_is_one_string_the_same_on_every_run(
    value: Any, text: str | None
) -> None:
    assert highway_text(value) == text


# ---------------------------------------------------------------------------
# The extract keeps the order the fold depends on
# ---------------------------------------------------------------------------


def _unsorted_pbf(path: Path) -> None:
    """Nodes with ids descending: the PBF format asks for ascending."""
    nodes = [(2, 0.101, 0.100), (1, 0.100, 0.100)]
    ways = [(10, [1, 2], {"highway": "residential"})]
    _write_pbf(path, nodes=nodes, ways=ways)


def _ways_first_pbf(path: Path) -> None:
    """A way written before the nodes it uses: not type-then-id order either."""
    import osmium

    header = osmium.io.Header()
    header.add_box(
        osmium.osm.Box(osmium.osm.Location(0.0, 0.0), osmium.osm.Location(1.0, 1.0))
    )
    with osmium.SimpleWriter(str(path), header=header, overwrite=True) as writer:
        writer.add_way(
            osmium.osm.mutable.Way(id=10, nodes=[1, 2], tags={"highway": "residential"})
        )
        writer.add_node(osmium.osm.mutable.Node(id=1, location=(0.100, 0.100)))
        writer.add_node(osmium.osm.mutable.Node(id=2, location=(0.101, 0.100)))


@pytest.mark.unit
@pytest.mark.parametrize(
    ("write", "first_out_of_order"),
    [
        pytest.param(_unsorted_pbf, ["node 1"], id="ids-descending"),
        pytest.param(_ways_first_pbf, ["node 1", "node 2"], id="ways-before-nodes"),
    ],
)
def test_an_unsorted_pbf_is_refused_only_when_the_order_matters(
    tmp_path: Path, write: Any, first_out_of_order: list[str]
) -> None:
    pbf = tmp_path / "unsorted.osm.pbf"
    write(pbf)
    profile = resolve_profile("ghsci_pedestrian")
    bounds = (0.09, 0.09, 0.11, 0.11)
    extract_network_xml(
        source_pbf=pbf, required_bounds=bounds, profile=profile, work_dir=tmp_path / "a"
    )  # the ordinary build never cared
    with pytest.raises(NetworkExtractionError) as caught:
        extract_network_xml(
            source_pbf=pbf,
            required_bounds=bounds,
            profile=profile,
            work_dir=tmp_path / "b",
            require_sorted=True,
        )
    assert caught.value.error_code == "osm_pbf_unsorted"
    assert caught.value.context["first_out_of_order"] == first_out_of_order


@pytest.mark.unit
def test_a_sorted_pbf_passes_the_order_check(tmp_path: Path) -> None:
    pbf = tmp_path / "sorted.osm.pbf"
    _write_pbf(
        pbf,
        nodes=[(1, 0.100, 0.100), (2, 0.101, 0.100)],
        ways=[(10, [1, 2], {"highway": "residential"})],
    )
    extract_network_xml(
        source_pbf=pbf,
        required_bounds=(0.09, 0.09, 0.11, 0.11),
        profile=resolve_profile("ghsci_pedestrian"),
        work_dir=tmp_path / "x",
        require_sorted=True,
    )


# ---------------------------------------------------------------------------
# The build, on networks small enough to read
# ---------------------------------------------------------------------------


def _params(
    dangle: float | None = 15.0,
    *,
    crs: str = _CRS,
    retain_all: bool = False,
    **settings: Any,
) -> NetworkLoaderParams:
    return NetworkLoaderParams(
        feature_type_id=str(uuid4()),
        target_crs=crs,
        builder_backend=LEGACY_FOLD_BACKEND,
        retain_all=retain_all,
        legacy_fold={"dangle_prune_m": dangle},
        **settings,
    )


def _fold(
    tmp_path: Path,
    nodes: list[tuple[int, float, float]],
    ways: list[tuple[int, list[int], dict[str, str]]],
    *,
    dangle: float | None = 15.0,
    retain_all: bool = False,
    **settings: Any,
) -> tuple[nx.MultiDiGraph, dict[str, int], pd.DataFrame, pd.DataFrame]:
    pbf = tmp_path / "net.osm.pbf"
    _write_pbf(pbf, nodes=nodes, ways=ways)
    report: dict[str, int] = {}
    graph, _ = NetworkLoader()._build_graph(
        pbf_path=pbf,
        region_polygon=_REGION,
        params=_params(dangle, retain_all=retain_all, **settings),
        target_crs=_CRS,
        work_dir=tmp_path / "work",
        fold_report=report,
    )
    nodes_flat, edges_flat = write_network_parquet(
        graph, tmp_path / "nodes.parquet", tmp_path / "edges.parquet", highway=True
    )
    return graph, report, nodes_flat, edges_flat


def _chain(tags: dict[str, str], *, first: int = 1, last: int = 2) -> Any:
    """One street from ``first`` to ``last`` through a bend, two dead ends."""
    positions = {1: (0.100, 0.1000), 2: (0.102, 0.1000), 3: (0.101, 0.1002)}
    nodes = [(i, *positions[i]) for i in (1, 2, 3)]
    return nodes, [(10, [first, 3, last], tags)], positions


def _first_vertex(edges: pd.DataFrame) -> tuple[float, float]:
    return tuple(np.round(shapely.get_coordinates(edges.geometry.iloc[0])[0], 3))  # type: ignore[return-value]


def _node_xy(nodes: pd.DataFrame, osmid: int) -> tuple[float, float]:
    row = nodes[nodes["osmid"] == osmid].iloc[0]
    return (round(float(row["x"]), 3), round(float(row["y"]), 3))


@pytest.mark.unit
def test_a_two_way_street_is_one_edge_stored_the_way_networkx_last_visited_it(
    tmp_path: Path,
) -> None:
    nodes, ways, _ = _chain(
        {
            "highway": "residential",
            "name": "Calle Mayor",
            "maxspeed": "30",
            "lanes": "2",
        }
    )
    graph, report, nodes_flat, edges_flat = _fold(tmp_path, nodes, ways)
    assert isinstance(graph, nx.MultiDiGraph)
    assert report["arcs_read"] == 2 and report["streets_folded"] == 1
    # Only the tags the fold reads are kept on the edges it copies: the way kind (and
    # the direction OSMnx derived from the tags), nothing that changes the shape.
    kept = set(graph.edges[1, 2, 0]) - {"osmid", "length", "geometry", "reversed"}
    assert kept == {"highway", "oneway"}
    assert report["merged_distinct_ways"] == 0
    assert len(edges_flat) == 1
    edge = edges_flat.iloc[0]
    # Nodes are added in id order, so the edge is stored as (1, 2); the arc networkx
    # visits last is the one from node 2, and it is that arc's geometry that stays.
    assert (edge.u, edge.v, edge.key) == (1, 2, 0)
    assert _first_vertex(edges_flat) == _node_xy(nodes_flat, 2)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("first", "last", "starts_at"),
    [(1, 2, 1), (2, 1, 2)],
    ids=["one-way-from-the-lower-id", "one-way-from-the-higher-id"],
)
def test_a_one_way_street_keeps_the_direction_it_is_driven(
    tmp_path: Path, first: int, last: int, starts_at: int
) -> None:
    nodes, ways, _ = _chain(
        {"highway": "residential", "oneway": "yes"}, first=first, last=last
    )
    _, report, nodes_flat, edges_flat = _fold(tmp_path, nodes, ways)
    assert report["arcs_read"] == 1 and report["streets_folded"] == 1
    assert (edges_flat.iloc[0].u, edges_flat.iloc[0].v) == (1, 2)
    assert _first_vertex(edges_flat) == _node_xy(nodes_flat, starts_at)


@pytest.mark.unit
def test_two_ways_meeting_on_one_key_are_one_street_and_the_last_arc_wins(
    tmp_path: Path,
) -> None:
    nodes = [(1, 0.100, 0.100), (2, 0.101, 0.100)]
    ways = [
        (10, [1, 2], {"highway": "residential", "oneway": "yes"}),
        (11, [2, 1], {"highway": "service", "oneway": "yes"}),
    ]
    graph, report, _, edges_flat = _fold(tmp_path, nodes, ways)
    assert report["arcs_read"] == 2 and report["streets_folded"] == 1
    assert report["merged_distinct_ways"] == 1
    assert len(edges_flat) == 1
    # networkx's own fold of the same two arcs, in the order they were added
    directed = nx.MultiDiGraph()
    directed.add_edge(1, 2, key=0, osmid=10)
    directed.add_edge(2, 1, key=0, osmid=11)
    expected = directed.to_undirected().edges[1, 2, 0]["osmid"]
    assert graph.edges[1, 2, 0]["osmid"] == expected == 11
    assert edges_flat.iloc[0].highway == "service"


@pytest.mark.unit
def test_merged_ways_of_different_kinds_are_one_sorted_string(tmp_path: Path) -> None:
    nodes = [(1, 0.100, 0.1000), (2, 0.102, 0.1000), (3, 0.101, 0.1002)]
    ways = [
        (10, [1, 3], {"highway": "service"}),
        (11, [3, 2], {"highway": "residential"}),
    ]
    _, _, _, edges_flat = _fold(tmp_path, nodes, ways)
    assert list(edges_flat.highway) == ["residential|service"]


@pytest.mark.unit
def test_short_stubs_go_after_simplification_and_longer_ones_stay(
    tmp_path: Path,
) -> None:
    """Simplification comes first (inside legacy's graph_from_polygon), the prune last:
    a 20 m spur made of two ways is already one 20 m edge, and stays."""
    deg = 1e-5  # about 1.11 m of latitude
    hub_row = [(1, 0.1000, 0.1000), (2, 0.1010, 0.1000), (3, 0.1020, 0.1000)]
    nodes = [
        *hub_row,
        (4, 0.1010, 0.1000 + 10 * deg),  # 11.1 m north: a short dead end
        (5, 0.1010, 0.1000 - 18 * deg),  # 20.0 m south: a longer one
        (6, 0.1010 + 9 * deg, 0.1000),  # a 10 m spur ...
        (7, 0.1010 + 18 * deg, 0.1000),  # ... that continues, 20 m in all
    ]
    ways = [
        (10, [1, 2, 3], {"highway": "residential"}),
        (11, [2, 4], {"highway": "residential"}),
        (12, [2, 5], {"highway": "residential"}),
        (13, [2, 6, 7], {"highway": "residential"}),
    ]
    _, report, nodes_flat, edges_flat = _fold(tmp_path, nodes, ways)
    assert report["edges_pruned"] == report["nodes_pruned"] == 1
    assert 4 not in set(nodes_flat.osmid)
    assert {5, 7} <= set(nodes_flat.osmid)
    assert 6 not in set(nodes_flat.osmid)  # simplified away
    kept = {tuple(sorted((int(r.u), int(r.v)))) for r in edges_flat.itertuples()}
    assert kept == {(1, 2), (2, 3), (2, 5), (2, 7)}
    assert edges_flat.length.min() > 15.0


def _spurs() -> tuple[list[tuple[int, float, float]], list[Any]]:
    """The network of the test above: a street, two dead ends and a two-way spur."""
    deg = 1e-5
    nodes = [
        (1, 0.1000, 0.1000),
        (2, 0.1010, 0.1000),
        (3, 0.1020, 0.1000),
        (4, 0.1010, 0.1000 + 10 * deg),
        (5, 0.1010, 0.1000 - 18 * deg),
        (6, 0.1010 + 9 * deg, 0.1000),
        (7, 0.1010 + 18 * deg, 0.1000),
    ]
    ways = [
        (10, [1, 2, 3], {"highway": "residential"}),
        (11, [2, 4], {"highway": "residential"}),
        (12, [2, 5], {"highway": "residential"}),
        (13, [2, 6, 7], {"highway": "residential"}),
    ]
    return nodes, ways


@pytest.mark.unit
@pytest.mark.parametrize(
    "settings",
    [
        pytest.param({"profile": "walking"}, id="walking"),
        pytest.param({"profile": "cycling"}, id="cycling"),
        pytest.param({"profile": "driving"}, id="driving"),
        pytest.param({"connection_threshold": 2}, id="threshold"),
    ],
)
def test_the_fold_builds_with_the_projects_own_street_network_settings(
    tmp_path: Path, settings: dict[str, Any]
) -> None:
    """Legacy's network is the fold with the default settings; a project that changes
    them still gets the fold, of the network it asked for."""
    _, report, _, edges_flat = _fold(tmp_path, *_spurs(), **settings)
    assert report["streets_folded"] == len(edges_flat) + report["edges_pruned"]
    kept = {tuple(sorted((int(r.u), int(r.v)))) for r in edges_flat.itertuples()}
    assert kept == {(1, 2), (2, 3), (2, 5), (2, 7)}


@pytest.mark.unit
def test_an_unsimplified_fold_keeps_the_chain_nodes_and_prunes_what_is_then_short(
    tmp_path: Path,
) -> None:
    """Without simplification the spur stays two 10 m edges, so its far end is a short
    dead end the prune drops: a different network, as asked."""
    _, report, nodes_flat, edges_flat = _fold(
        tmp_path, *_spurs(), apply_osmnx_simplify=False
    )
    assert 6 in set(nodes_flat.osmid)
    assert {4, 7}.isdisjoint(set(nodes_flat.osmid))
    assert report["edges_pruned"] == 2
    kept = {tuple(sorted((int(r.u), int(r.v)))) for r in edges_flat.itertuples()}
    assert kept == {(1, 2), (2, 3), (2, 5), (2, 6)}


@pytest.mark.unit
def test_the_prune_counts_dropped_edges_and_dropped_nodes_apart(tmp_path: Path) -> None:
    """A street on its own that is shorter than the prune length goes with both its
    ends: one edge, two nodes (it takes ``retain_all`` to keep such a street)."""
    deg = 1e-5
    nodes = [
        (1, 0.1000, 0.1000),
        (2, 0.1010, 0.1000),
        (3, 0.1020, 0.1000),
        (4, 0.1000, 0.1020),
        (5, 0.1000, 0.1020 + 9 * deg),  # 10 m from node 4, joined to nothing else
    ]
    ways = [
        (10, [1, 2, 3], {"highway": "residential"}),
        (11, [4, 5], {"highway": "residential"}),
    ]
    _, report, nodes_flat, edges_flat = _fold(tmp_path, nodes, ways, retain_all=True)
    assert report["edges_pruned"] == 1 and report["nodes_pruned"] == 2
    assert set(nodes_flat.osmid) == {1, 3} and len(edges_flat) == 1


@pytest.mark.unit
def test_without_a_prune_length_nothing_is_dropped(tmp_path: Path) -> None:
    deg = 1e-5
    nodes = [
        (1, 0.1000, 0.1000),
        (2, 0.1010, 0.1000),
        (3, 0.1020, 0.1000),
        (4, 0.1010, 0.1000 + 10 * deg),  # a short dead end, as in the test above
    ]
    ways = [
        (10, [1, 2, 3], {"highway": "residential"}),
        (11, [2, 4], {"highway": "residential"}),
    ]
    _, report, nodes_flat, edges_flat = _fold(tmp_path, nodes, ways, dangle=None)
    assert report["edges_pruned"] == 0
    assert 4 in set(nodes_flat.osmid) and len(edges_flat) == 3


@pytest.mark.unit
def test_the_folded_graph_has_one_arc_per_street_and_no_reverse_arc(
    tmp_path: Path,
) -> None:
    nodes = [(1, 0.100, 0.100), (2, 0.101, 0.100), (3, 0.102, 0.100)]
    ways = [(10, [1, 2, 3], {"highway": "residential"})]
    graph, _, _, edges_flat = _fold(tmp_path, nodes, ways)
    assert isinstance(graph, nx.MultiDiGraph)
    assert not any(graph.has_edge(v, u, k) for u, v, k in graph.edges(keys=True))
    assert edges_flat.duplicated(["u", "v", "key"]).sum() == 0


@pytest.mark.unit
def test_the_fold_is_refused_for_a_region_with_too_many_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nodes, ways, _ = _chain({"highway": "residential"})
    pbf = tmp_path / "net.osm.pbf"
    _write_pbf(pbf, nodes=nodes, ways=ways)
    monkeypatch.setattr(network_module, "LEGACY_FOLD_MAX_SELECTED_NODES", 2)
    with pytest.raises(NetworkExtractionError) as caught:
        NetworkLoader()._build_graph(
            pbf_path=pbf,
            region_polygon=_REGION,
            params=_params(),
            target_crs=_CRS,
            work_dir=tmp_path / "work",
        )
    assert caught.value.error_code == "legacy_fold_too_large"
    assert caught.value.context == {"selected_nodes": 3, "limit": 2}


@pytest.mark.unit
def test_a_prune_that_leaves_no_street_is_an_error_not_an_empty_network(
    tmp_path: Path,
) -> None:
    deg = 1e-5
    nodes = [(1, 0.1000, 0.1000), (2, 0.1000, 0.1000 + 9 * deg)]  # one 10 m street
    ways = [(10, [1, 2], {"highway": "residential"})]
    with pytest.raises(NetworkExtractionError) as caught:
        _fold(tmp_path, nodes, ways)  # 15 m prune: both ends are dead ends
    assert caught.value.error_code == "osm_network_graph_empty"
    assert caught.value.context == {"dangle_prune_m": 15.0}
    (tmp_path / "shorter").mkdir()
    _, report, _, edges_flat = _fold(tmp_path / "shorter", nodes, ways, dangle=5.0)
    assert report["edges_pruned"] == 0 and len(edges_flat) == 1


@pytest.mark.unit
def test_the_fold_reads_an_unsorted_pbf_as_an_error_not_a_different_network(
    tmp_path: Path,
) -> None:
    pbf = tmp_path / "unsorted.osm.pbf"
    _unsorted_pbf(pbf)
    with pytest.raises(NetworkExtractionError, match="not ordered"):
        NetworkLoader()._build_graph(
            pbf_path=pbf,
            region_polygon=_REGION,
            params=_params(),
            target_crs=_CRS,
            work_dir=tmp_path / "work",
        )


# ---------------------------------------------------------------------------
# The real Las Palmas data, from the bundled 2023 extract
# ---------------------------------------------------------------------------

_GOLDEN_REGION = sg.box(-15.428, 28.105, -15.418, 28.114)
_GOLDEN_CRS = "EPSG:32628"


def _build_bundled(
    work: Path,
) -> tuple[dict[str, int], pd.DataFrame, pd.DataFrame, Path, Path]:
    report: dict[str, int] = {}
    graph, _ = NetworkLoader()._build_graph(
        pbf_path=_BUNDLED_PBF,
        region_polygon=_GOLDEN_REGION,
        params=_params(crs=_GOLDEN_CRS),
        target_crs=_GOLDEN_CRS,
        work_dir=work / "work",
        fold_report=report,
    )
    nodes_path, edges_path = work / "nodes.parquet", work / "edges.parquet"
    nodes_flat, edges_flat = write_network_parquet(
        graph, nodes_path, edges_path, highway=True
    )
    return report, nodes_flat, edges_flat, nodes_path, edges_path


def _canonical(
    report: dict[str, int], nodes: pd.DataFrame, edges: pd.DataFrame
) -> dict[str, Any]:
    """What the build decided, without the last bits of floating point that differ
    between platforms: ids, keys, ends and direction, vertex counts, way kinds, and
    lengths and the two end vertices to the millimetre."""
    rows = []
    for e in edges.sort_values(["u", "v", "key"]).itertuples(index=False):
        xy = shapely.get_coordinates(e.geometry)
        rows.append(
            [
                int(e.u),
                int(e.v),
                int(e.key),
                round(float(e.length), 4),
                e.highway,
                len(xy),
                *np.round(xy[0], 3).tolist(),
                *np.round(xy[-1], 3).tolist(),
            ]
        )
    return {
        "report": report,
        "nodes": [
            [int(r.osmid), int(r.street_count)]
            for r in nodes.sort_values("osmid").itertuples()
        ],
        "edges": rows,
    }


@pytest.mark.unit
def test_the_bundled_extract_builds_the_network_it_always_has(tmp_path: Path) -> None:
    """A golden master of the whole build on real data (a 1 km square of Las Palmas in
    the 2023 extract bundled with ghsci). It pins what a columnar port must reproduce
    without OSMnx: the same ids and keys, the same ends in the same order, the same
    direction of every edge. Regenerate on purpose with GHSCI_REGENERATE_PARITY=1."""
    report, nodes, edges, *_ = _build_bundled(tmp_path)
    actual = _canonical(report, nodes, edges)
    golden_path = _FIXTURES / "las_palmas_2023_fold_golden.json"
    if _REGENERATE:
        golden_path.write_text(json.dumps(actual, separators=(",", ":")) + "\n")
    golden = json.loads(golden_path.read_text())
    assert actual["report"] == golden["report"]
    assert actual["nodes"] == golden["nodes"]
    assert len(actual["edges"]) == len(golden["edges"])
    for got, want in zip(actual["edges"], golden["edges"], strict=True):
        assert got[:3] == want[:3], (got, want)  # u, v, key
        assert got[4:6] == want[4:6], (got, want)  # way kind, vertex count
        assert got[3:4] + got[6:] == pytest.approx(want[3:4] + want[6:], abs=2e-3)
    assert golden["report"]["edges_pruned"] > 0  # the region has stubs to drop
    assert any("|" in row[4] for row in golden["edges"] if row[4])  # and merged kinds


@pytest.mark.unit
def test_the_network_is_the_same_bytes_under_every_hash_seed(tmp_path: Path) -> None:
    """OSMnx lists merged way kinds in set order, which follows PYTHONHASHSEED, and
    networkx iterates sets when it folds. The artifact must not depend on either."""
    code = (
        "import sys, hashlib, pathlib\n"
        "import shapely.geometry as sg\n"
        "from ghsci.loaders.builtins.network import NetworkLoader, NetworkLoaderParams\n"
        "from ghsci.spatial.network_io import write_network_parquet\n"
        "out = pathlib.Path(sys.argv[1]); out.mkdir(parents=True)\n"
        "params = NetworkLoaderParams(feature_type_id='00000000-0000-0000-0000-0000000000a1',"
        " target_crs='EPSG:32628', builder_backend='legacy_osmnx_xml',"
        " legacy_fold={'dangle_prune_m': 15.0})\n"
        f"region = sg.box{tuple(_GOLDEN_REGION.bounds)!r}\n"
        f"graph, _ = NetworkLoader()._build_graph(pbf_path=pathlib.Path({str(_BUNDLED_PBF)!r}),"
        " region_polygon=region, params=params, target_crs='EPSG:32628', work_dir=out / 'work',"
        " fold_report={})\n"
        "write_network_parquet(graph, out / 'n.parquet', out / 'e.parquet', highway=True)\n"
        "print(hashlib.sha256((out / 'n.parquet').read_bytes() + (out / 'e.parquet').read_bytes()).hexdigest())\n"
    )
    src = os.pathsep.join(
        filter(
            None,
            [
                str(Path(ghsci.__file__).resolve().parents[1]),
                os.environ.get("PYTHONPATH"),
            ],
        )
    )
    hashes = {}
    for seed in ("1", "2", "3"):
        done = subprocess.run(
            [sys.executable, "-c", code, str(tmp_path / f"seed-{seed}")],
            env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": src},
            capture_output=True,
            text=True,
            check=True,
        )
        hashes[seed] = done.stdout.strip().splitlines()[-1]
    assert len(set(hashes.values())) == 1, hashes


@pytest.mark.unit
def test_building_the_fold_makes_no_network_request(tmp_path: Path) -> None:
    """The fold runs OSMnx's graph code on the PBF ghsci already holds: nothing is
    downloaded, so switching a project to the legacy methodology never fetches OSM
    data a second time."""
    boom = AssertionError("the legacy build touched the network")
    with (
        mock.patch("socket.socket.connect", side_effect=boom),
        mock.patch("socket.create_connection", side_effect=boom),
        mock.patch("requests.sessions.Session.send", side_effect=boom),
        mock.patch("httpx.Client.send", side_effect=boom),
    ):
        report, nodes, edges, *_ = _build_bundled(tmp_path)
    assert len(edges) > 100 and report["arcs_read"] > len(edges)


@pytest.mark.unit
def test_the_identity_hash_follows_keys_direction_and_way_kind(tmp_path: Path) -> None:
    _, nodes, edges, *_ = _build_bundled(tmp_path)
    base = legacy_network_sha256(nodes, edges)
    assert len(base) == 64

    reversed_edges = edges.copy()
    geoms = reversed_edges.geometry.to_numpy(dtype=object).copy()
    geoms[0] = shapely.reverse(geoms[0])
    reversed_edges["geometry"] = geoms
    assert legacy_network_sha256(nodes, reversed_edges) != base  # direction

    rekeyed = edges.copy()
    rekeyed.loc[rekeyed.index[0], "key"] += 7
    assert legacy_network_sha256(nodes, rekeyed) != base  # key

    other_kind = edges.copy()
    other_kind.loc[other_kind.index[0], "highway"] = "path"
    assert legacy_network_sha256(nodes, other_kind) != base  # way kind
    assert (
        legacy_network_sha256(nodes.iloc[::-1], edges.iloc[::-1]) == base
    )  # row order


# ---------------------------------------------------------------------------
# What the artifact says about itself
# ---------------------------------------------------------------------------


def _derive(
    tmp_path: Path, loader: NetworkLoader, *, fold: bool = True
) -> tuple[dict[str, Any], dict[str, Any], Path]:
    """Derive a network with the builder patched out, folded or the ordinary OSMnx
    one: the sentinel's attributes, the artifact's meta.json and where it landed."""
    region_upstream, _ = _make_region_upstream()
    osm_upstream = _make_osm_upstream(tmp_path / "fake.pbf")
    osm_upstream.raw_asset.path.touch()
    ctx = _make_ctx(
        work_dir=tmp_path,
        params_dict=_net_params(
            feature_type_id=str(uuid4()),
            apply_osmnx_simplify=True,
            **({"legacy_fold": {"dangle_prune_m": 15.0}} if fold else {}),
        ).model_dump(),
    )
    [sentinel] = loader.derive(
        ctx, {"region": region_upstream, "osm": osm_upstream}
    ).features
    attrs = sentinel.attributes_json
    landing = Path(attrs["nodes_path"]).parent
    return attrs, json.loads((landing / "meta.json").read_text()), landing


@pytest.mark.unit
def test_the_folded_artifact_says_how_it_was_built(
    tmp_path: Path,
    patched_loader: NetworkLoader,  # noqa: F811
) -> None:
    """The ordinary OSMnx build's sentinel and meta.json, plus the fold's block and
    its table hash in place of the whole-graph one, and the way kind on every edge."""
    import geopandas as gpd

    attrs, meta, landing = _derive(tmp_path, patched_loader)
    extra = ["legacy_fold", "semantic_legacy_network_sha256"]
    assert sorted(attrs) == sorted([*_SENTINEL_KEYS_COMMON, *extra])
    assert sorted(meta) == sorted([*_META_KEYS_COMMON, *extra])
    assert "semantic_graph_sha256" not in meta
    # the hash is that of the tables on disk
    assert meta["semantic_legacy_network_sha256"] == legacy_network_sha256(
        gpd.read_parquet(landing / "nodes.parquet"),
        gpd.read_parquet(landing / "edges.parquet"),
    )
    # The patched builder reports no counts; what is always there is the request and
    # whether legacy could have fetched the region in one go.
    assert meta["legacy_fold"] == {
        "version": "legacy-fold-v1",
        "dangle_prune_m": 15.0,
        "single_overpass_request": True,
    }
    assert attrs["legacy_fold"] == meta["legacy_fold"]
    assert attrs["profile_bidirectional"] is True  # the artifact is read as symmetric
    assert "highway" in gpd.read_parquet(landing / "edges.parquet").columns


@pytest.mark.unit
def test_an_ordinary_osmnx_build_writes_no_way_kind_column_and_no_fold_block(
    tmp_path: Path,
    patched_loader: NetworkLoader,  # noqa: F811
) -> None:
    """Existing projects keep their artifact bytes: the column and the block are the
    fold's alone."""
    import geopandas as gpd

    attrs, meta, landing = _derive(tmp_path, patched_loader, fold=False)
    assert "legacy_fold" not in attrs and "legacy_fold" not in meta
    assert "semantic_graph_sha256" in meta
    assert "highway" not in gpd.read_parquet(landing / "edges.parquet").columns


@pytest.mark.unit
def test_the_fold_block_is_the_request_the_counts_the_build_reported_and_the_flag(
    tmp_path: Path,
    patched_loader: NetworkLoader,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whatever the builder puts in its report reaches meta.json and the sentinel
    unchanged, beside the request and the one-request flag."""
    synthetic_build = NetworkLoader._build_graph
    counts = {
        "arcs_read": 8,
        "merged_distinct_ways": 1,
        "streets_folded": 5,
        "edges_pruned": 2,
        "nodes_pruned": 2,
    }

    def reporting(
        self: NetworkLoader, *, fold_report: dict[str, int], **kwargs: Any
    ) -> Any:
        fold_report.update(counts)
        return synthetic_build(self, **kwargs)

    monkeypatch.setattr(NetworkLoader, "_build_graph", reporting)
    attrs, meta, _ = _derive(tmp_path, patched_loader)
    expected = {
        "version": "legacy-fold-v1",
        "dangle_prune_m": 15.0,
        **counts,
        "single_overpass_request": True,
    }
    assert meta["legacy_fold"] == expected
    assert attrs["legacy_fold"] == expected


@pytest.mark.unit
def test_a_region_legacy_could_not_have_fetched_in_one_request_is_flagged(
    tmp_path: Path,
    patched_loader: NetworkLoader,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Such a legacy run merged several Overpass responses, in an order a PBF cannot
    reproduce: the network is built and says so, instead of claiming a match."""
    monkeypatch.setattr(
        network_module, "legacy_single_overpass_request", lambda polygon: False
    )
    with caplog.at_level("WARNING", logger=network_module.__name__):
        attrs, meta, _ = _derive(tmp_path, patched_loader)
    assert meta["legacy_fold"]["single_overpass_request"] is False
    assert attrs["legacy_fold"]["single_overpass_request"] is False
    assert any("several requests" in r.getMessage() for r in caplog.records)
