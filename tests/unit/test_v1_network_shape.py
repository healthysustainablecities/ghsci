"""Methodology v1 network shape: edge-intersection AOI truncation and
size-threshold component retention — on a toy table where legacy_v0's
both-endpoints-inside truncation severs a crossing street and its
largest-only pass deletes a real detached neighbourhood.

Layout (EPSG:4326 degrees, region = box(0, -0.1, 0.1, 0.1)):

    main component inside the region: 1 —— 2 —— 3
    a street CROSSING the boundary:   3 —— 9   (9 sits outside, x = 0.2)
    a pocket reached only via 9:      9 —— 10 —— 11   (10, 11 inside)
    a detached 3-node neighbourhood:  4 —— 5 —— 6   (inside, no link to 1-3)
    a 2-node fragment:                7 —— 8   (inside)

The pocket is the review's "truncation manufactures the fragments the
component pass then deletes": v0 drops node 9, which splits 10-11 off the
main component, and largest-only then discards the pocket.
"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Point, box

from ghsci.spatial.columnar_network import (
    ColumnarNetworkOptions,
    _truncate_polygon,
    build_columnar_network,
)
from ghsci.storage.interfaces.osm_network import (
    OsmNetworkReadSpec,
    OsmNetworkReadStats,
    RawDirectedNetwork,
)

pytestmark = pytest.mark.unit

_XY = {
    1: (0.01, 0.0),
    2: (0.02, 0.0),
    3: (0.03, 0.0),
    9: (0.20, 0.0),  # outside the region
    10: (0.09, 0.02),
    11: (0.09, 0.04),
    4: (0.05, 0.05),
    5: (0.06, 0.05),
    6: (0.07, 0.05),
    7: (0.05, -0.05),
    8: (0.06, -0.05),
}
_LINKS = [(1, 2), (2, 3), (3, 9), (9, 10), (10, 11), (4, 5), (5, 6), (7, 8)]


def _tables() -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    nodes = gpd.GeoDataFrame(
        {"id": list(_XY), "street_count": [1] * len(_XY)},
        geometry=[Point(xy) for xy in _XY.values()],
        crs="EPSG:4326",
    )
    endpoints = [e for u, v in _LINKS for e in ((u, v), (v, u))]
    edges = gpd.GeoDataFrame(
        {
            "u": [u for u, _ in endpoints],
            "v": [v for _, v in endpoints],
            "length": [1.0] * len(endpoints),
        },
        geometry=[LineString([_XY[u], _XY[v]]) for u, v in endpoints],
        crs="EPSG:4326",
    )
    return nodes, edges


class _Reader:
    def __init__(self, nodes: gpd.GeoDataFrame, edges: gpd.GeoDataFrame) -> None:
        self._network = RawDirectedNetwork(
            nodes=nodes,
            edges=edges,
            stats=OsmNetworkReadStats(10, 3, len(nodes), len(nodes), 3, len(edges)),
        )

    def read(self, **_: object) -> RawDirectedNetwork:
        return self._network


def _build(options: ColumnarNetworkOptions):
    nodes, edges = _tables()
    return build_columnar_network(
        reader=_Reader(nodes, edges),
        pbf_path=Path("unused.pbf"),
        region_polygon=box(0.0, -0.1, 0.1, 0.1),
        guarded_polygon=box(-0.1, -0.1, 0.3, 0.1),
        read_spec=OsmNetworkReadSpec(
            required_tags=("highway",), exclusions=(), bidirectional=True
        ),
        target_crs="EPSG:3857",
        options=options,
    )


def test_edge_intersection_truncation_keeps_the_crossing_street() -> None:
    nodes, edges = _tables()
    region = box(0.0, -0.1, 0.1, 0.1)

    v0_nodes, v0_edges = _truncate_polygon(nodes, edges, region)
    assert 9 not in set(v0_nodes["id"])
    assert not ((v0_edges["u"] == 3) & (v0_edges["v"] == 9)).any()

    v1_nodes, v1_edges = _truncate_polygon(nodes, edges, region, edge_intersection=True)
    assert 9 in set(v1_nodes["id"])  # boundary node retained
    assert ((v1_edges["u"] == 3) & (v1_edges["v"] == 9)).any()


def test_component_min_nodes_keeps_real_neighbourhoods_and_drops_fragments() -> None:
    # retain_all=True keeps every fragment through the guarded stage so the
    # final-stage policy is what is under test.
    v0 = _build(ColumnarNetworkOptions(simplify=False, retain_all=False))
    # largest-only + node truncation: 4-5-6 and 7-8 gone, AND the pocket
    # 10-11 lost because dropping boundary node 9 severed it.
    assert set(v0.nodes.osmid) == {1, 2, 3}

    v1 = _build(
        ColumnarNetworkOptions(
            simplify=False,
            retain_all=True,
            component_min_nodes=3,
            edge_intersection_truncation=True,
        )
    )
    kept = set(v1.nodes.osmid)
    assert {1, 2, 3, 9, 10, 11} <= kept  # main + boundary node + the pocket
    assert {4, 5, 6} <= kept  # a real detached neighbourhood survives
    assert not {7, 8} & kept  # the 2-node fragment is an artifact
    assert v1.stage_counts["final_component"].nodes == len(kept)


def test_component_min_nodes_precedes_largest_only() -> None:
    """With retain_all False the guarded stage still takes the largest
    component (protecting the simplifier); at the FINAL stage a size threshold
    replaces the second largest-only pass rather than stacking under it."""
    v1 = _build(
        ColumnarNetworkOptions(simplify=False, retain_all=False, component_min_nodes=2)
    )
    # Guarded largest-only keeps 1-2-3-9-10-11; v0 node truncation then drops
    # 9, splitting the pocket off. A final threshold of 2 keeps BOTH pieces —
    # a second largest-only pass would have deleted the pocket.
    assert set(v1.nodes.osmid) == {1, 2, 3, 10, 11}


def test_options_reject_non_positive_threshold() -> None:
    with pytest.raises(ValueError, match="component_min_nodes"):
        ColumnarNetworkOptions(component_min_nodes=0)


def test_loader_params_refuse_v1_shape_on_the_legacy_builder() -> None:
    from ghsci.loaders.builtins.network import NetworkLoaderParams

    with pytest.raises(ValueError, match="columnar_v1"):
        NetworkLoaderParams(
            feature_type_id="x",
            builder_backend="legacy_osmnx_xml",
            edge_intersection_truncation=True,
        )
    NetworkLoaderParams(feature_type_id="x", component_min_nodes=20)  # columnar OK
