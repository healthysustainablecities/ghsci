"""Graph-free columnar network-core contracts."""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Point, box

from ghsci.spatial.columnar_network import (
    ColumnarNetworkBuildError,
    ColumnarNetworkOptions,
    build_columnar_network,
    semantic_network_tables_sha256,
)
from ghsci.storage.interfaces.osm_network import (
    OsmNetworkReadSpec,
    OsmNetworkReadStats,
    RawDirectedNetwork,
)


class _Reader:
    def __init__(self, nodes: gpd.GeoDataFrame, edges: gpd.GeoDataFrame) -> None:
        self._network = RawDirectedNetwork(
            nodes=nodes,
            edges=edges,
            stats=OsmNetworkReadStats(10, 3, len(nodes), len(nodes), 3, len(edges)),
        )

    def read(self, **_: object) -> RawDirectedNetwork:
        return self._network


def _tables() -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    coordinates = {
        1: (0.0, 0.0),
        2: (0.01, 0.0),
        3: (0.02, 0.0),
        4: (0.05, 0.0),
        5: (0.06, 0.0),
    }
    nodes = gpd.GeoDataFrame(
        {"id": list(coordinates), "street_count": [1, 2, 1, 1, 1]},
        geometry=[Point(coordinates[node]) for node in coordinates],
        crs="EPSG:4326",
    )
    endpoints = [(1, 2), (2, 1), (2, 3), (3, 2), (4, 5), (5, 4)]
    edges = gpd.GeoDataFrame(
        {
            "u": [u for u, _ in endpoints],
            "v": [v for _, v in endpoints],
            "length": [1.0] * len(endpoints),
        },
        geometry=[LineString([coordinates[u], coordinates[v]]) for u, v in endpoints],
        crs="EPSG:4326",
    )
    return nodes, edges


def _build(
    nodes: gpd.GeoDataFrame,
    edges: gpd.GeoDataFrame,
    *,
    options: ColumnarNetworkOptions,
):
    return build_columnar_network(
        reader=_Reader(nodes, edges),
        pbf_path=Path("unused.pbf"),
        region_polygon=box(0.0, -0.1, 0.1, 0.1),
        guarded_polygon=box(-0.1, -0.1, 0.1, 0.1),
        read_spec=OsmNetworkReadSpec(
            required_tags=("highway",), exclusions=(), bidirectional=True
        ),
        target_crs="EPSG:3857",
        options=options,
    )


@pytest.mark.unit
def test_core_selects_largest_component_and_counts_guarded_streets() -> None:
    nodes, edges = _tables()
    result = _build(
        nodes, edges, options=ColumnarNetworkOptions(simplify=False, retain_all=False)
    )

    assert result.nodes.osmid.tolist() == [1, 2, 3]
    assert len(result.edges) == 4
    assert dict(zip(result.nodes.osmid, result.nodes.street_count, strict=True)) == {
        1: 1,
        2: 2,
        3: 1,
    }
    assert result.nodes.crs.to_string() == "EPSG:3857"
    assert result.stage_counts["guarded_raw"].nodes == 5
    assert result.stage_counts["final_component"].nodes == 3
    assert set(result.stage_seconds) == {
        "pbf_read",
        "validate",
        "guarded_component",
        "simplify",
        "truncate",
        "final_component",
        "project",
        "canonicalize",
        "total",
    }
    assert result.stage_seconds["total"] >= 0
    assert result.peak_rss_bytes > 0


@pytest.mark.unit
def test_core_connection_threshold_filters_components_when_retaining_all() -> None:
    nodes, edges = _tables()
    result = _build(
        nodes,
        edges,
        options=ColumnarNetworkOptions(
            simplify=False, retain_all=True, connection_threshold=3
        ),
    )
    assert result.nodes.osmid.tolist() == [1, 2, 3]


@pytest.mark.unit
def test_compiled_simplifier_collapses_interstitial_node() -> None:
    nodes, edges = _tables()
    result = _build(
        nodes, edges, options=ColumnarNetworkOptions(simplify=True, retain_all=False)
    )
    assert result.nodes.osmid.tolist() == [1, 3]
    assert len(result.edges) == 2
    assert result.edges["length"].tolist() == [2.0, 2.0]


@pytest.mark.unit
def test_core_rejects_edge_with_missing_endpoint() -> None:
    nodes, edges = _tables()
    edges.loc[0, "u"] = 999
    with pytest.raises(ColumnarNetworkBuildError) as exc:
        _build(
            nodes,
            edges,
            options=ColumnarNetworkOptions(simplify=False, retain_all=True),
        )
    assert exc.value.error_code == "osm_incomplete_way_references"


@pytest.mark.unit
def test_semantic_hash_ignores_parallel_edge_key_labels() -> None:
    nodes, edges = _tables()
    result = _build(
        nodes, edges, options=ColumnarNetworkOptions(simplify=False, retain_all=False)
    )
    parallel = result.edges.iloc[[0, 0]].copy().reset_index(drop=True)
    parallel.loc[1, "length"] += 0.25
    parallel["key"] = [0, 1]
    relabeled = parallel.copy()
    relabeled["key"] = [1, 0]
    assert semantic_network_tables_sha256(
        result.nodes, parallel
    ) == semantic_network_tables_sha256(result.nodes, relabeled)
