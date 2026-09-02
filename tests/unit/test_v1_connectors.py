"""Methodology v1 routing corrections: symmetric charged connectors, snap
cap, and offset unit scaling — pinned against hand-computed toy networks,
with legacy_v0 asserted unchanged on the same inputs.

Toy edge: LineString (0,0)→(10,0), planar length 10, routing (geodesic)
length 11 → scale 1.1. Destination at (4,3): projection at along=4,
connector 3.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import shapely
from shapely.geometry import LineString, Point

from ghsci.indicators.builtins._accessibility_core import (
    NetworkLocation,
    _batch_nearest_distance,
    _EdgeIndex,
    _snap_points_to_edges,
    _unit_scale,
    connect_points_to_network,
    distance_from_network_location,
)
from ghsci.indicators.builtins.accessibility import (
    _endpoint_unit_scale,
    _load_sample_point_endpoints,
)
from ghsci.indicators.methodology import resolve_methodology

pytestmark = pytest.mark.unit

V0 = resolve_methodology("legacy_v0")
V1 = resolve_methodology("v1")


def _toy_index() -> _EdgeIndex:
    edge = LineString([(0, 0), (10, 0)])
    return _EdgeIndex(
        tree=shapely.STRtree([edge]),
        geoms=[edge],
        endpoints=[(0, 1)],
        lengths=[10.0],
        scales=[1.1],
    )


def test_unit_scale_pins_degenerate_ratios_to_one() -> None:
    assert _unit_scale(11.0, 10.0) == pytest.approx(1.1)
    assert _unit_scale(0.0, 10.0) == 1.0
    assert _unit_scale(11.0, 0.0) == 1.0


def test_destination_snap_v0_is_unchanged_and_v1_is_symmetric_and_scaled() -> None:
    index = _toy_index()
    (v0,) = _snap_points_to_edges(index, [Point(4, 3)])
    assert v0 is not None
    # Legacy: along-edge only, planar, connector NOT charged.
    assert (v0.n1_distance, v0.n2_distance) == (pytest.approx(4.0), pytest.approx(6.0))
    (none_policy,) = _snap_points_to_edges(index, [Point(4, 3)], V0)
    assert none_policy is not None
    assert (none_policy.n1_distance, none_policy.n2_distance) == (
        pytest.approx(4.0),
        pytest.approx(6.0),
    )

    (v1,) = _snap_points_to_edges(index, [Point(4, 3)], V1)
    assert v1 is not None
    # v1: offsets scaled into the edge-weight metric, connector charged on BOTH.
    assert v1.n1_distance == pytest.approx(4 * 1.1 + 3)
    assert v1.n2_distance == pytest.approx(6 * 1.1 + 3)


def test_snap_cap_drops_teleporting_destinations_and_counts_them() -> None:
    index = _toy_index()
    far = Point(4, 800)  # 800 m off the street: across a river, not a walk
    near = Point(4, 3)
    snaps = _snap_points_to_edges(index, [far, near], V1)
    assert snaps[0] is None and snaps[1] is not None

    # A graph with just the two endpoint nodes and the one edge.
    import rustworkx as rx

    g = rx.PyGraph(multigraph=False)
    g.add_node({}), g.add_node({})
    g.add_edge(0, 1, 11.0)
    stats: dict[str, int] = {}
    distances = _batch_nearest_distance(
        rx_graph=g,
        edge_index=index,
        destinations=[far, near],
        max_distance_m=1500.0,
        policy=V1,
        stats=stats,
    )
    assert stats["unsnapped_destinations"] == 1
    # Node 0 seeded from the NEAR destination only: 4*1.1 + 3.
    assert distances[0] == pytest.approx(7.4)


def test_origin_connection_v1_scales_offsets_and_flags_unconnected() -> None:
    index = _toy_index()
    (loc_v0,) = connect_points_to_network(index, [Point(4, 3)])
    assert (loc_v0.n1_distance, loc_v0.n2_distance) == (
        pytest.approx(4.0),
        pytest.approx(6.0),
    )
    assert loc_v0.connector_distance == pytest.approx(3.0)
    assert loc_v0.unconnected is False

    (loc_v1,) = connect_points_to_network(index, [Point(4, 3)], V1)
    assert loc_v1.n1_distance == pytest.approx(4.4)
    assert loc_v1.n2_distance == pytest.approx(6.6)
    assert loc_v1.connector_distance == pytest.approx(3.0)  # connector stays planar
    assert loc_v1.unconnected is False
    assert distance_from_network_location(loc_v1, {0: 20.0, 1: 12.0}) == pytest.approx(
        3.0 + min(20.0 + 4.4, 12.0 + 6.6)
    )

    (far,) = connect_points_to_network(index, [Point(4, 800)], V1)
    assert far.unconnected is True


def test_persisted_endpoint_offsets_rescale_only_under_v1() -> None:
    import rustworkx as rx

    g = rx.PyGraph(multigraph=False)
    for _ in range(3):
        g.add_node({})
    g.add_edge(0, 1, 11.0)  # geodesic weight for a planar-10 edge

    rows = [
        SimpleNamespace(
            id="sp-a",
            type_slug="sample_point",
            attributes_json={
                "n1": "10",
                "n2": "11",
                "n1_distance": 4.0,
                "n2_distance": 6.0,
            },
        ),
    ]
    nid_to_idx: dict[Any, int] = {10: 0, 11: 1, 12: 2}

    v0 = _load_sample_point_endpoints(rows, nid_to_idx, rx_graph=g, policy=V0)["sp-a"]
    assert (v0.n1_distance, v0.n2_distance) == (4.0, 6.0)

    v1 = _load_sample_point_endpoints(rows, nid_to_idx, rx_graph=g, policy=V1)["sp-a"]
    assert v1.n1_distance == pytest.approx(4.4)
    assert v1.n2_distance == pytest.approx(6.6)


def test_endpoint_unit_scale_degenerate_cases_pin_to_one() -> None:
    import rustworkx as rx

    g = rx.PyGraph(multigraph=False)
    for _ in range(3):
        g.add_node({})
    g.add_edge(0, 1, 11.0)

    assert _endpoint_unit_scale(g, 0, 1, 10.0) == pytest.approx(1.1)
    assert _endpoint_unit_scale(g, 0, 0, 10.0) == 1.0  # loop edge
    assert _endpoint_unit_scale(g, 0, 2, 10.0) == 1.0  # no folded edge
    assert _endpoint_unit_scale(g, None, 1, 10.0) == 1.0  # endpoint not in graph
    assert _endpoint_unit_scale(g, 0, 1, 0.0) == 1.0  # zero offset sum
    assert _endpoint_unit_scale(None, 0, 1, 10.0) == 1.0


def test_grid_rows_surface_unconnected_origins_as_low_coverage() -> None:
    from uuid import uuid4

    from ghsci.indicators.builtins.grid_accessibility import (
        GRID_ACCESSIBILITY,
        GridAccessibilityParams,
        _GridRoutingContext,
        _score_rows,
    )

    spec = GRID_ACCESSIBILITY[0]
    ok_id, cut_id = uuid4(), uuid4()
    routing = _GridRoutingContext(
        rx_graph=None,
        edge_index=_toy_index(),
        origins=(
            (ok_id, NetworkLocation(0, 1, 4.0, 6.0, 3.0)),
            (cut_id, NetworkLocation(0, 1, 4.0, 6.0, 900.0, unconnected=True)),
        ),
        network_crs="EPSG:3857",
    )
    rows = list(
        _score_rows(
            routing,
            {0: 100.0, 1: 100.0},
            GridAccessibilityParams(),
            spec,
            stats={"unsnapped_destinations": 2},
        )
    )
    by_id = {r.feature_id: r for r in rows}
    assert by_id[ok_id].quality_flag == "ok"
    assert by_id[ok_id].lineage_json["unsnapped_destinations"] == 2
    cut = by_id[cut_id]
    assert (cut.value, cut.quality_flag) == (0.0, "low_coverage")
    assert cut.lineage_json["reason"] == "origin_unconnected"
