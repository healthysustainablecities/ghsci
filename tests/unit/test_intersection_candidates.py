"""Tier 2 — which nodes can become intersections (``intersection_candidates``).

Legacy GHSCI recounts every node's streets after it has folded the network and
dropped its short dead ends (``_03``), because the count OSMnx stored was made
before either. ``legacy_v4_16`` asks for that recount; every other methodology
keeps the stored count. These tests pin the recount itself, that only the
methodologies that ask for it get it, the memo keys that tell the two apart, and
what each rule gives on a real network (a 1 km square of Las Palmas).
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import networkx as nx
import numpy as np
import pandas as pd
import pytest
import shapely.geometry as sg

import ghsci.indicators.builtins.accessibility as accessibility
from ghsci.indicators.builtins._accessibility_config import DensityProducerParams
from ghsci.indicators.builtins.accessibility import (
    _candidate_degrees,
    _consolidate_table_intersections,
    _density_kernel,
    _density_per_sample,
    _intersection_points,
    _intersection_rule,
)
from ghsci.indicators.builtins.city_profile import IntersectionCountParams
from ghsci.indicators.builtins.city_profile import (
    intersection_count as compute_intersection_count,  # generated, named by slug
)
from ghsci.indicators.methodology import resolve_methodology
from tests.unit.test_indicator_covariates import (
    REGION_SOURCE_RECORD_REF,
    _feat,
    _network_sentinel,
)
from tests.unit.test_legacy_network_construction import _GOLDEN_CRS, _build_bundled

pytestmark = pytest.mark.unit

STORED = "stored_street_count"
RECOUNTED = "recounted_degree"


def _tables(
    stored: list[int], edges: list[tuple[int, int]], *, spacing_m: float = 100.0
) -> Any:
    """Nodes 1..n in a row ``spacing_m`` apart (too far apart to merge) and an
    edge table with one row per ``(u, v)``."""
    n = len(stored)
    nodes = pd.DataFrame(
        {
            "osmid": list(range(1, n + 1)),
            "x": [spacing_m * i for i in range(n)],
            "y": [0.0] * n,
            "street_count": stored,
        }
    )
    edge_table = pd.DataFrame(
        {
            "u": [u for u, _ in edges],
            "v": [v for _, v in edges],
            "key": [0] * len(edges),
        }
    )
    return SimpleNamespace(
        nodes=nodes, edges=edge_table, target_crs="EPSG:3857", artifact_sha256="t"
    )


# ---------------------------------------------------------------------------
# The recount
# ---------------------------------------------------------------------------


def test_the_recount_is_the_number_of_edge_rows_that_end_at_a_node() -> None:
    """Parallel edges count each, an edge counts at both its ends whichever way it
    is stored, a self-loop counts twice (as in networkx's degree, which is what
    legacy's recount gives on a graph with one arc per street), and a node left
    with no edge counts none."""
    tables = _tables(
        [3, 3, 1, 2, 2, 5],
        [(1, 2), (1, 3), (4, 1), (2, 2), (4, 5), (5, 4)],
    )
    assert _candidate_degrees(tables, RECOUNTED).tolist() == [3, 3, 1, 3, 2, 0]


def test_the_default_rule_is_the_stored_count_and_needs_no_edge_table() -> None:
    tables = _tables([3, 1, 2], [])
    del tables.edges
    assert _candidate_degrees(tables, STORED).tolist() == [3, 1, 2]


def test_an_unknown_rule_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown intersection_candidates"):
        _candidate_degrees(_tables([1], []), "whatever")


# ---------------------------------------------------------------------------
# What counts as an intersection
# ---------------------------------------------------------------------------


def test_a_node_the_prune_left_with_one_street_is_a_dead_end_under_the_recount() -> (
    None
):
    """Node 1 was a junction when OSMnx counted (stored 3) and has one street
    left; node 2 was a dead end (stored 1) and has two. Four nodes, 100 m apart."""
    tables = _tables([3, 1, 2, 3], [(1, 9), (2, 3), (2, 4), (3, 4), (4, 8)])
    stored = _consolidate_table_intersections(tables.nodes, 12.0)
    recounted = _consolidate_table_intersections(
        tables.nodes, 12.0, _candidate_degrees(tables, RECOUNTED)
    )
    assert stored[:, 0].tolist() == [0.0, 200.0, 300.0]  # nodes 1, 3, 4
    assert recounted[:, 0].tolist() == [100.0, 200.0, 300.0]  # nodes 2, 3, 4


def test_without_a_tolerance_the_recount_decides_the_degree_three_rule() -> None:
    # Streets left at nodes 1, 2, 3: three, two, three.
    tables = _tables([3, 3, 3], [(1, 2), (1, 3), (1, 3), (3, 2)])
    for rule, expected in ((STORED, [0.0, 100.0, 200.0]), (RECOUNTED, [0.0, 200.0])):
        points = _intersection_points(
            rx_graph=None,
            kdtree=None,
            intersection_count_tolerance_m=None,
            graph=tables,
            intersection_candidates=rule,
        )
        assert points[:, 0].tolist() == expected, rule


class _Recorder:
    """Stands in for the run-scoped artifact cache: records each lookup."""

    def __init__(self, *, compute: bool) -> None:
        self.calls: list[tuple[str, Any]] = []
        self._compute = compute

    def get_or_compute(self, namespace: str, key: Any, compute: Any) -> Any:
        self.calls.append((namespace, key))
        return compute() if self._compute else {}


def test_the_memo_key_names_the_rule_only_when_it_is_not_the_default() -> None:
    """tests/unit/test_network_identity_pins.py pins the default key; the other rule
    must not be served the default's points from the run-scoped cache."""
    tables = _tables([3, 3, 3], [(1, 2), (1, 3), (2, 3)])
    cache = _Recorder(compute=True)
    for rule in (STORED, RECOUNTED):
        _intersection_points(
            rx_graph=None,
            kdtree=None,
            intersection_count_tolerance_m=12.0,
            graph=tables,
            shared_artifacts=cache,  # type: ignore[arg-type]
            intersection_candidates=rule,
        )
    assert cache.calls == [
        ("intersection_points", ("t", 12.0)),
        ("intersection_points", ("t", 12.0, RECOUNTED)),
    ]


def test_the_density_memo_key_names_the_rule_only_when_it_is_not_the_default() -> None:
    ctx = SimpleNamespace(sentinel=SimpleNamespace(attributes_json={}))
    grid_cells: list[Any] = []
    cell_pop: dict[Any, float] = {}
    cache = _Recorder(compute=False)
    for rule in (STORED, RECOUNTED):
        _density_per_sample(
            ctx,  # type: ignore[arg-type]
            grid_cells=grid_cells,
            cell_pop=cell_pop,
            params=DensityProducerParams(),
            shared_artifacts=cache,  # type: ignore[arg-type]
            intersection_candidates=rule,
        )
    plain, named = (key for _, key in cache.calls)
    assert named == (*plain, RECOUNTED)
    assert RECOUNTED not in plain


# ---------------------------------------------------------------------------
# Only the methodology that asks gets the recount
# ---------------------------------------------------------------------------


def test_only_legacy_v4_16_asks_for_the_recount() -> None:
    assert [
        (v, _intersection_rule(SimpleNamespace(methodology=resolve_methodology(v))))
        for v in ("legacy_v0", "v1", "legacy_v4_16")
    ] == [("legacy_v0", STORED), ("v1", STORED), ("legacy_v4_16", RECOUNTED)]
    assert _intersection_rule(None) == STORED  # a kernel run without a context


def test_the_density_kernel_hands_the_methodologys_rule_to_the_density_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(accessibility, "_prepare_routing", lambda *a, **k: object())

    def spy(ctx: Any, **kwargs: Any) -> dict[Any, Any]:
        seen.append(kwargs["intersection_candidates"])
        return {}

    monkeypatch.setattr(accessibility, "_density_per_sample", spy)
    params = DensityProducerParams()
    inputs = {"grid_cells": [], "pop": {}}
    for version in ("legacy_v0", "legacy_v4_16"):
        kernel_ctx = SimpleNamespace(
            shared_artifacts=None, methodology=resolve_methodology(version)
        )
        _density_kernel(inputs, params, "intersection", kernel_ctx)  # type: ignore[arg-type]
    _density_kernel(inputs, params, "intersection", None)
    assert seen == [STORED, RECOUNTED, STORED]


def test_the_region_count_follows_the_methodologys_rule(tmp_path: Path) -> None:
    """Node 0 is a junction with three streets. Node 10 had three when OSMnx counted
    (stored 3) and has one left, so it is an intersection under the stored count
    and a dead end under the recount."""
    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:4326"
    nodes = {
        0: (0.001, 0.001, 3),
        1: (0.0015, 0.001, 1),
        2: (0.0005, 0.001, 1),
        3: (0.001, 0.0015, 1),
        10: (0.0015, 0.0015, 3),
        11: (0.0016, 0.0016, 1),
    }
    for nid, (x, y, count) in nodes.items():
        graph.add_node(nid, x=x, y=y, street_count=count)
    for v in (1, 2, 3):
        graph.add_edge(0, v, length=50.0)
    graph.add_edge(10, 11, length=15.0)
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 0.002, 0.002),
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    # One cell over the whole region: the legacy methodology counts by the cells that
    # touch it (S4.4); the others by the region's polygon.
    cell = _feat("grid_cell", sg.box(0.0, 0.0, 0.002, 0.002))
    inputs = {
        "region": [region],
        "network": [_network_sentinel(graph, tmp_path)],
        "grid_cells": [cell],
        "cell_overlap": {region.id: {cell.id: 1.0}},
    }
    params = IntersectionCountParams(intersection_count_tolerance_m=None)

    def count(ctx: Any) -> int:
        (row,) = compute_intersection_count(ctx, inputs, params)
        return int(row.value)

    def context(version: str) -> Any:
        return SimpleNamespace(
            shared_artifacts=None, methodology=resolve_methodology(version)
        )

    assert count(None) == 2
    assert count(context("legacy_v0")) == 2
    assert count(context("legacy_v4_16")) == 1


# ---------------------------------------------------------------------------
# On a real network
# ---------------------------------------------------------------------------


def test_the_two_rules_on_a_square_of_las_palmas() -> None:
    """A 1 km square of the bundled 2023 extract, built the legacy way. Of its 385
    nodes the recount changes the street count of 74 (the stored one was made on
    the guarded graph, before the fold, the prune and the cut at the region's
    edge), and it takes the consolidated intersections from 173 to 170."""
    with tempfile.TemporaryDirectory() as work:
        _report, nodes, edges, *_ = _build_bundled(Path(work))
    tables = SimpleNamespace(
        nodes=nodes[["osmid", "x", "y", "street_count"]].reset_index(drop=True),
        edges=edges,
        target_crs=_GOLDEN_CRS,
        artifact_sha256=uuid4().hex,
    )
    stored = tables.nodes["street_count"].to_numpy()
    recounted = _candidate_degrees(tables, RECOUNTED).to_numpy()
    assert len(stored) == 385
    assert int(np.count_nonzero(stored != recounted)) == 74

    def points(rule: str, tolerance: float | None) -> int:
        return len(
            _intersection_points(
                rx_graph=None,
                kdtree=None,
                intersection_count_tolerance_m=tolerance,
                graph=tables,
                intersection_candidates=rule,
            )
        )

    assert (points(STORED, 12.0), points(RECOUNTED, 12.0)) == (173, 170)
    assert (points(STORED, None), points(RECOUNTED, None)) == (346, 292)
