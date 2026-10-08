"""Tier 2 — streets that start and end at one node in the destination snap
(``snap_to_self_loops``).

Legacy GHSCI snaps a destination to its nearest edge over every edge in its table
(``ORDER BY e.geom <-> point LIMIT 1``), loops included, and gates open-space entry
points on a street within 30 m the same way. ghsci's snap index leaves loops out, so a
destination whose nearest street is a loop snaps to the next one; ``legacy_v4_16``
asks for them. These tests pin what the index holds, where a destination near a loop
snaps and what that does to the distance from a node, the cache keys that keep the two
indexes apart, and which methodologies ask.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest
from shapely.geometry import LineString, Point

import ghsci.indicators.builtins.accessibility as accessibility
from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators.builtins._accessibility_core import (
    _batch_nearest_distance,
    _build_edge_index_tables,
    _build_rx_network_tables,
    _snap_points_to_edges,
)
from ghsci.indicators.methodology import resolve_methodology

pytestmark = pytest.mark.unit


def _network_with_a_loop() -> SimpleNamespace:
    """Node 1 at (0, 0), node 2 at (200, 0), a 200 m street between them, and a
    240 m loop at node 2: out 60 m north, 60 m east, 60 m south, 60 m back."""
    ring = LineString([(200, 0), (200, 60), (260, 60), (260, 0), (200, 0)])
    nodes = pd.DataFrame(
        {"osmid": [1, 2], "x": [0.0, 200.0], "y": [0.0, 0.0], "street_count": [1, 3]}
    )
    edges = pd.DataFrame(
        {
            "u": [1, 2],
            "v": [2, 2],
            "key": [0, 0],
            "length": [200.0, 240.0],
            "geometry": [LineString([(0, 0), (200, 0)]), ring],
        }
    )
    return SimpleNamespace(
        nodes=nodes, edges=edges, target_crs="EPSG:3857", artifact_sha256="loops"
    )


def test_the_index_leaves_a_loop_out_unless_asked() -> None:
    tables = _network_with_a_loop()
    _graph, _kdtree, nid = _build_rx_network_tables(tables)
    assert len(_build_edge_index_tables(tables, nid).geoms) == 1
    with_loops = _build_edge_index_tables(tables, nid, self_loops=True)
    assert len(with_loops.geoms) == 2
    assert with_loops.endpoints[1] == (nid[2], nid[2])


def test_a_destination_beside_a_loop_snaps_onto_it_and_is_as_far_as_the_short_way_round() -> (
    None
):
    """(230, 80) is 20 m above the loop's top side, 90 m along the loop from node 2
    one way and 150 m the other. Without the loop the nearest street is the 200 m one,
    ending at node 2: the destination lands on node 2 itself."""
    tables = _network_with_a_loop()
    graph, _kdtree, nid = _build_rx_network_tables(tables)
    destination = [Point(230, 80)]

    def distances(self_loops: bool) -> dict[int, float]:
        index = _build_edge_index_tables(tables, nid, self_loops=self_loops)
        return _batch_nearest_distance(
            rx_graph=graph,
            edge_index=index,
            destinations=destination,
            max_distance_m=5_000.0,
            policy=None,
        )

    without = distances(False)
    assert without[nid[2]] == pytest.approx(0.0, abs=1e-9)
    assert without[nid[1]] == pytest.approx(200.0)

    loop = distances(True)
    assert loop[nid[2]] == pytest.approx(90.0)  # the short way round
    assert loop[nid[1]] == pytest.approx(290.0)


def test_the_snap_onto_a_loop_has_both_ends_at_its_node() -> None:
    tables = _network_with_a_loop()
    _graph, _kdtree, nid = _build_rx_network_tables(tables)
    index = _build_edge_index_tables(tables, nid, self_loops=True)
    (snap,) = _snap_points_to_edges(index, [Point(230, 80)])
    assert snap is not None
    assert snap.n1_idx == snap.n2_idx == nid[2]
    assert sorted((snap.n1_distance, snap.n2_distance)) == pytest.approx([90.0, 150.0])


def test_the_shared_routing_substrate_holds_the_loop_when_asked() -> None:
    """``shared_network_routing`` is what the producers share; the flag has to reach
    the index it builds."""
    sentinel = SimpleNamespace(attributes_json={"artifact_sha256": "loops"})
    tables = _network_with_a_loop()
    plain = accessibility.shared_network_routing(sentinel, tables)
    with_loops = accessibility.shared_network_routing(sentinel, tables, self_loops=True)
    assert plain is not None and with_loops is not None
    assert len(plain.edge_index.geoms) == 1
    assert len(with_loops.edge_index.geoms) == 2


def test_the_two_indexes_are_cached_apart_and_the_default_key_is_unchanged() -> None:
    keys: list[tuple[str, Any]] = []

    class Recorder(RunScopedArtifactCache):
        def get_or_compute(self, namespace: str, key: Any, compute: Any) -> Any:
            keys.append((namespace, key))
            return None

    sentinel = SimpleNamespace(
        attributes_json={"artifact_sha256": "abc", "profile": "ghsci_pedestrian"}
    )
    cache = Recorder()
    accessibility.shared_network_routing(sentinel, None, cache)  # type: ignore[arg-type]
    accessibility.shared_network_routing(sentinel, None, cache, self_loops=True)  # type: ignore[arg-type]
    assert keys == [
        ("network_routing", ("abc",)),
        ("network_routing", ("abc", "self_loops")),
    ]


def test_only_legacy_v4_16_asks_for_loops() -> None:
    assert {
        v: resolve_methodology(v).snap_to_self_loops
        for v in ("legacy_v0", "v1", "legacy_v4_16")
    } == {"legacy_v0": False, "v1": False, "legacy_v4_16": True}


def test_both_routing_preparations_hand_the_methodologys_choice_to_the_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sample-point producers (``_shared_routing_prep``) and the grid producers
    (``_prepare_grid_routing``) each build the routing substrate; each must pass the
    methodology's ``snap_to_self_loops`` on."""
    import ghsci.indicators.builtins.grid_accessibility as grid_accessibility
    import ghsci.spatial.network_io as network_io

    seen: list[tuple[str, bool]] = []

    def spy(*_args: Any, self_loops: bool = False, **_kwargs: Any) -> None:
        seen.append(("spy", self_loops))

    monkeypatch.setattr(accessibility, "shared_network_routing", spy)
    monkeypatch.setattr(grid_accessibility, "shared_network_routing", spy)
    monkeypatch.setattr(
        network_io, "load_network_tables_from_feature", lambda *_a, **_k: None
    )
    sentinel = SimpleNamespace(
        type_slug="network", attributes_json={"artifact_sha256": "abc"}
    )
    for version in ("legacy_v0", "legacy_v4_16"):
        policy = resolve_methodology(version)
        accessibility._shared_routing_prep(sentinel, None, [], None, policy=policy)
        grid_accessibility._prepare_grid_routing(
            SimpleNamespace(shared_artifacts=None, methodology=policy),
            {"network": [sentinel]},
        )
    assert seen == [("spy", False), ("spy", False), ("spy", True), ("spy", True)]
