"""The columnar network's final shape: both-endpoints-inside AOI truncation
and largest-only component retention, on a toy table where the truncation
severs a crossing street and the component pass deletes what that cut off.

Layout (EPSG:4326 degrees, region = box(0, -0.1, 0.1, 0.1)):

    main component inside the region: 1 —— 2 —— 3
    a street CROSSING the boundary:   3 —— 9   (9 sits outside, x = 0.2)
    a pocket reached only via 9:      9 —— 10 —— 11   (10, 11 inside)
    a detached 3-node neighbourhood:  4 —— 5 —— 6   (inside, no link to 1-3)
    a 2-node fragment:                7 —— 8   (inside)

Truncation drops node 9, which splits 10-11 off the main component, and
largest-only then discards the pocket.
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


def test_truncation_cuts_the_crossing_street_and_keeps_the_largest_component() -> None:
    nodes, edges = _tables()
    kept_nodes, kept_edges = _truncate_polygon(nodes, edges, box(0.0, -0.1, 0.1, 0.1))
    assert 9 not in set(kept_nodes["id"])
    assert not ((kept_edges["u"] == 3) & (kept_edges["v"] == 9)).any()

    built = _build(ColumnarNetworkOptions(simplify=False, retain_all=False))
    # 4-5-6 and 7-8 gone, AND the pocket 10-11 lost because dropping node 9
    # severed it.
    assert set(built.nodes.osmid) == {1, 2, 3}
