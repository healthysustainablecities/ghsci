"""Tier 2 — legacy GHSCI's nearest-destination distances (``destination_leg_cap_m``).

Legacy computes, at every node, ``min over destination end nodes s whose NETWORK distance
to the node is within the cap (inclusive) of offset(s) + network_distance(s)``, with the
offset a whole number of metres, then rounds the node's distance to whole metres. ghsci's
own search is one multi-source search whose radius bounds offset plus network distance
together and which does not round. ``legacy_v4_16`` asks for legacy's; these tests pin
what each does where they differ, and which methodologies ask.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from ghsci.indicators.builtins._accessibility_core import (
    _build_rx_network_tables,
    _DestSnap,
    distances_from_snaps,
)
from ghsci.indicators.methodology import resolve_methodology

pytestmark = pytest.mark.unit

LEGACY = resolve_methodology("legacy_v4_16")
OWN = resolve_methodology("legacy_v0")


def _chain(*lengths: float) -> tuple[object, dict[int, int]]:
    """Nodes 1, 2, 3, ... in a row, joined by streets of the given lengths."""
    n = len(lengths) + 1
    nodes = pd.DataFrame(
        {"osmid": range(1, n + 1), "x": np.cumsum([0.0, *lengths]), "y": 0.0}
    )
    edges = pd.DataFrame(
        {"u": range(1, n), "v": range(2, n + 1), "key": 0, "length": list(lengths)}
    )
    tables = SimpleNamespace(nodes=nodes, edges=edges, target_crs="EPSG:3857")
    graph, _kdtree, nid = _build_rx_network_tables(tables, bidirectional=True)
    return graph, nid


def _at(
    graph: object,
    nid: dict[int, int],
    *seeds: tuple[int, float],
    policy: object,
    cap: float = 1500.0,
) -> dict[int, float]:
    """Distance at each node (1-based) from destinations that snapped onto the node
    ``seed[0]`` with offset ``seed[1]`` (the other end of their edge is the same node)."""
    snaps = [
        _DestSnap(nid[node], nid[node], offset, float("inf")) for node, offset in seeds
    ]
    field = distances_from_snaps(graph, snaps, cap, policy)
    return {node: float(field[idx]) for node, idx in nid.items()}


# ---------------------------------------------------------------------------
# The cap bounds the network leg, not the total
# ---------------------------------------------------------------------------


def test_a_seed_whose_leg_is_over_the_cap_cannot_win_even_when_its_total_is_shorter() -> (
    None
):
    """Node 2 is 505 m from a destination with no offset (node 1) and 480 m from one with a
    200 m offset (node 3). Legacy: the first leg is over 500, so only the second counts:
    680. ghsci's own search bounds the total and takes the 505."""
    graph, nid = _chain(505.0, 480.0)
    seeds = ((1, 0.0), (3, 200.0))
    assert _at(graph, nid, *seeds, policy=LEGACY)[2] == 680.0
    assert _at(graph, nid, *seeds, policy=OWN)[2] == 505.0


def test_the_offset_is_added_after_the_cap_so_a_distance_can_pass_it() -> None:
    graph, nid = _chain(480.0)
    assert _at(graph, nid, (1, 60.0), policy=LEGACY)[2] == 540.0  # leg 480, offset 60


def test_a_node_with_no_seed_within_the_cap_has_no_distance() -> None:
    graph, nid = _chain(600.0)
    reached = _at(graph, nid, (1, 0.0), policy=LEGACY)
    assert reached[1] == 0.0
    assert reached[2] == float("inf")


def test_the_cap_is_inclusive() -> None:
    graph, nid = _chain(500.0, 0.4)
    reached = _at(graph, nid, (1, 0.0), policy=LEGACY)
    assert reached[2] == 500.0  # exactly at the cap
    assert reached[3] == float("inf")  # 500.4 is past it, though it would round to 500


# ---------------------------------------------------------------------------
# Whole metres, half to even
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("offset", "expected"),
    [(2.5, 2.0), (3.5, 4.0), (2.4, 2.0), (2.6, 3.0)],
)
def test_the_offset_is_a_whole_number_of_metres_rounded_half_to_even(
    offset: float, expected: float
) -> None:
    graph, nid = _chain(100.0)
    assert _at(graph, nid, (1, offset), policy=LEGACY)[1] == expected


@pytest.mark.parametrize(
    ("length", "expected"),
    [(100.5, 100.0), (101.5, 102.0), (100.4, 100.0), (100.6, 101.0)],
)
def test_the_node_distance_is_a_whole_number_of_metres_rounded_half_to_even(
    length: float, expected: float
) -> None:
    graph, nid = _chain(length)
    assert _at(graph, nid, (1, 0.0), policy=LEGACY)[2] == expected
    assert (
        _at(graph, nid, (1, 0.0), policy=OWN)[2] == length
    )  # ghsci's own: as it comes


def test_the_offset_is_rounded_before_it_is_added_not_the_sum_after() -> None:
    """A 0.4 m offset and a 10.4 m leg: legacy stores the offset as 0, so the node
    is at 10.4, which rounds to 10; rounding only the sum (0.4 + 10.4 = 10.8) gives 11."""
    graph, nid = _chain(10.4)
    assert _at(graph, nid, (1, 0.4), policy=LEGACY)[2] == 10.0


def test_a_seed_on_a_graph_with_no_street_reaches_only_itself() -> None:
    import rustworkx as rx

    graph = rx.PyGraph(multigraph=False)
    graph.add_nodes_from([None, None])
    field = distances_from_snaps(
        graph, [_DestSnap(0, 0, 4.6, float("inf"))], 1500.0, LEGACY
    )
    assert field.tolist() == [5.0, float("inf")]


# ---------------------------------------------------------------------------
# Which methodology asks
# ---------------------------------------------------------------------------


def test_only_legacy_v4_16_asks_for_legacys_distances_and_its_cap_is_the_access_distance() -> (
    None
):
    assert {
        v: resolve_methodology(v).destination_leg_cap_m
        for v in ("legacy_v0", "v1", "legacy_v4_16")
    } == {"legacy_v0": None, "v1": None, "legacy_v4_16": 500.0}
