"""Methodology v1 routing corrections: symmetric charged connectors, snap
cap, and offset unit scaling — pinned against hand-computed toy networks,
with legacy_v0 asserted unchanged on the same inputs.

Toy edge: LineString (0,0)→(10,0), planar length 10, routing (geodesic)
length 11 → scale 1.1. Destination at (4,3): projection at along=4,
connector 3.
"""

from __future__ import annotations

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
from ghsci.storage.interfaces.feature import PointFeatures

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

    rows = PointFeatures(
        ids=["sp-a"],
        ingestion_run_ids=["run"],
        x=[0.0],
        y=[0.0],
        attributes={
            "n1": ["10"],
            "n2": ["11"],
            "n1_distance": ["4.0"],
            "n2_distance": ["6.0"],
        },
    )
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
    # Not a routed zero: no value, so the rollups leave these residents out
    # rather than counting them as having no access.
    assert (cut.value, cut.quality_flag) == (None, "null")
    assert cut.lineage_json["reason"] == "origin_unconnected"


def _connect_one_origin_at_a_time(
    edge_index: _EdgeIndex, points: list[Any], policy: Any = None
) -> list[NetworkLocation]:
    """The per-origin loop ``connect_points_to_network`` replaced, kept as the
    oracle for its batched GEOS calls."""
    import math

    import numpy as np

    scale_units = bool(policy is not None and policy.offset_unit_scaling)
    cap = policy.max_snap_m if policy is not None else None
    nearest = np.atleast_1d(edge_index.tree.nearest(points))
    out = []
    for point, position in zip(points, nearest, strict=True):
        index = int(position)
        edge = edge_index.geoms[index]
        n1, n2 = edge_index.endpoints[index]
        along = max(0.0, float(edge.project(point)))
        projected = edge.interpolate(along)
        n1_off = along
        n2_off = max(0.0, edge_index.lengths[index] - along)
        if scale_units:
            k = edge_index.scales[index] if index < len(edge_index.scales) else 1.0
            n1_off *= k
            n2_off *= k
        connector = float(point.distance(projected))
        forward_ok, backward_ok = (
            (edge_index.forward_ok[index], edge_index.backward_ok[index])
            if index < len(edge_index.forward_ok)
            and index < len(edge_index.backward_ok)
            else (True, True)
        )
        out.append(
            NetworkLocation(
                n1_idx=n1,
                n2_idx=n2,
                n1_distance=n1_off if backward_ok else math.inf,
                n2_distance=n2_off if forward_ok else math.inf,
                connector_distance=connector,
                unconnected=bool(cap is not None and connector > cap),
            )
        )
    return out


@pytest.mark.parametrize("policy", [None, V0, V1], ids=["none", "legacy_v0", "v1"])
@pytest.mark.parametrize("directed", [False, True], ids=["symmetric", "directed"])
def test_batched_connector_matches_the_per_origin_loop(
    policy: Any, directed: bool
) -> None:
    """Batching the three GEOS calls must not move a single offset: every
    field of every ``NetworkLocation`` equals the per-origin loop's, over bent
    multi-vertex edges, scaled offsets, one-way legality, origins on vertices
    and on edges, and origins far enough out to trip the v1 snap cap."""
    import numpy as np

    rng = np.random.default_rng(20260930)
    geoms, endpoints, lengths, scales = [], [], [], []
    for i in range(300):
        start = rng.uniform(0, 5_000, size=2)
        steps = rng.normal(0, 60, size=(int(rng.integers(1, 6)), 2))
        line = LineString(np.vstack([start, start + np.cumsum(steps, axis=0)]))
        geoms.append(line)
        endpoints.append((2 * i, 2 * i + 1))
        lengths.append(float(line.length))
        scales.append(float(rng.uniform(0.95, 1.08)))
    forward_ok = [bool(v) for v in rng.random(300) < 0.8] if directed else []
    backward_ok = (
        [
            bool(v) or not f
            for v, f in zip(rng.random(300) < 0.8, forward_ok, strict=True)
        ]
        if directed
        else []
    )
    index = _EdgeIndex(
        tree=shapely.STRtree(geoms),
        geoms=geoms,
        endpoints=endpoints,
        lengths=lengths,
        scales=scales,
        forward_ok=forward_ok,
        backward_ok=backward_ok,
    )
    points = [Point(xy) for xy in rng.uniform(-500, 5_500, size=(2_000, 2))]
    points += [Point(c) for g in geoms[:50] for c in g.coords]  # exactly on vertices
    points += [g.interpolate(0.37, normalized=True) for g in geoms[50:100]]
    points += [Point(-4_000, -4_000), Point(9_000, 200)]  # beyond any snap cap

    assert connect_points_to_network(index, points, policy) == (
        _connect_one_origin_at_a_time(index, points, policy)
    )
