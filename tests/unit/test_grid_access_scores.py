"""Tier 2 — grid access: a cell is the mean of its sample points' scores, under every methodology.

As legacy GHSCI computes it (``_12_aggregation``: ``groupby('grid_id').mean()`` then ``* 100``
for every ``pct_`` column). These tests pin it on a hand-built extract: which points belong to
which cell, the order of the division and the scaling, a category nobody reaches, and the public
transport map, which is the mean of the per-point maximum rather than the maximum of two means.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import shapely
from shapely.geometry import box

import ghsci.indicators.builtins.grid_accessibility as module
from ghsci.indicators.builtins.accessibility import DestinationField, _SampleArrays
from ghsci.indicators.builtins.destinations import ROUTED
from ghsci.indicators.builtins.grid_accessibility import (
    GridAccessibilityParams,
    _accessibility_kernel,
    grid_access_pt_any,
)
from ghsci.indicators.methodology import resolve_methodology
from ghsci.storage.interfaces.feature import PointFeatures

pytestmark = pytest.mark.unit

LEGACY = resolve_methodology("legacy_v4_16")
SPEC = next(d for d in ROUTED if d.key == "convenience")


def _cell(geometry: Any) -> Any:
    return SimpleNamespace(
        id=uuid4(),
        type_slug="grid_cell",
        geometry_wkb_hex=shapely.to_wkb(geometry, hex=True),
        attributes_json={},
    )


CELL_A, CELL_B, CELL_EMPTY = (
    _cell(box(0, 0, 1, 1)),
    _cell(box(1, 0, 2, 1)),
    _cell(box(2, 0, 3, 1)),
)
# Cell A holds two points, cell B three, the last point is in no cell.
POINTS = [(0.2, 0.5), (0.4, 0.5), (1.2, 0.5), (1.5, 0.5), (1.8, 0.5), (9.0, 9.0)]


def containment(ids: list[Any], points_xy: list[tuple[float, float]]) -> dict[Any, Any]:
    """Each point's stored containment edge, as the sample-point loader writes it:
    the first of cells A, B, C covering it."""
    return {
        point: cell.id
        for point, xy in zip(ids, points_xy, strict=True)
        for cell in [
            next(
                (
                    c
                    for c in (CELL_A, CELL_B, CELL_EMPTY)
                    if shapely.from_wkb(c.geometry_wkb_hex).covers(shapely.Point(xy))
                ),
                None,
            )
        ]
        if cell is not None
    }


def _run(
    monkeypatch: pytest.MonkeyPatch,
    distances: list[float],
    *,
    policy: Any = LEGACY,
    found: bool = True,
    params: GridAccessibilityParams | None = None,
    endpoints: dict[int, tuple[int, int, float, float]] | None = None,
    points_xy: list[tuple[float, float]] = POINTS,
    ids: list[Any] | None = None,
) -> dict[Any, Any]:
    """The rows of the kernel for sample points ``points_xy`` whose snapped nodes are at ``distances``."""
    n = len(points_xy)
    ids = ids or [uuid4() for _ in range(n)]
    n1, n2 = np.full(n, -1), np.full(n, -1)
    d1, d2 = np.zeros(n), np.zeros(n)
    has = np.zeros(n, dtype=bool)
    for k, (a, b, off_a, off_b) in (endpoints or {}).items():
        n1[k], n2[k], d1[k], d2[k], has[k] = a, b, off_a, off_b, True
    samples = _SampleArrays(
        ids=ids,
        node=np.arange(n),
        n1=n1,
        n2=n2,
        n1_distance=d1,
        n2_distance=d2,
        has_endpoints=has,
    )
    prep = SimpleNamespace(
        sentinel=SimpleNamespace(attributes_json={"artifact_sha256": "x"}),
        rx_graph=object(),
        edge_index=object(),
        net_crs="EPSG:4326",
        samples=samples,
    )
    monkeypatch.setattr(module, "_prepare_routing", lambda *_a, **_k: prep)
    monkeypatch.setattr(
        module,
        "nearest_destination_field",
        lambda **_k: DestinationField(
            found, np.array(distances, dtype=float) if found else None, {}
        ),
    )
    points = PointFeatures(
        ids=ids,
        ingestion_run_ids=[],
        x=np.array([p[0] for p in points_xy]),
        y=np.array([p[1] for p in points_xy]),
        attributes={},
    )
    rows = _accessibility_kernel(
        SimpleNamespace(methodology=policy, shared_artifacts=None),
        {
            "grid_cells": [CELL_A, CELL_B, CELL_EMPTY],
            "sample_points": points,
            "sample_point_cells": containment(ids, points_xy),
            "destinations": [],
        },
        params or GridAccessibilityParams(),
        SPEC,
    )
    return {row.feature_id: row for row in rows}


INF = float("inf")


def test_a_cell_is_the_mean_of_its_points_scores_times_one_hundred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    #           cell A          cell B                 outside
    rows = _run(monkeypatch, [100.0, 700.0, 100.0, 499.0, INF, 50.0])
    assert rows[CELL_A.id].value == 50.0  # one of two within 500 m
    # two of three: legacy divides first and scales after; 200 / 3 is another double
    assert rows[CELL_B.id].value == 2 / 3 * 100.0
    assert rows[CELL_B.id].value != 200.0 / 3.0
    assert rows[CELL_A.id].lineage_json["origins"] == 2
    assert rows[CELL_B.id].lineage_json["origins"] == 3


def test_a_cell_without_a_sample_point_has_no_value_and_a_point_in_no_cell_counts_nowhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _run(monkeypatch, [100.0, 100.0, 100.0, 100.0, 100.0, 100.0])
    assert set(rows) == {CELL_A.id, CELL_B.id}
    assert rows[CELL_A.id].value == rows[CELL_B.id].value == 100.0


def test_an_unreachable_point_scores_zero_in_its_cells_mean(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _run(monkeypatch, [100.0, INF, INF, INF, 400.0, 100.0])
    assert rows[CELL_A.id].value == 50.0
    assert rows[CELL_B.id].value == 1 / 3 * 100.0


def test_a_point_is_as_far_as_the_nearer_of_its_two_edge_ends_plus_the_walk_to_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Legacy's ``create_full_nodes``: the distance of a sample point is the least of its two end
    nodes' distances plus the along-edge offsets, not the distance of the node it was snapped to.
    Point 0 snaps to node 0 (100 m), but its edge runs from node 0, 450 m along the edge, to
    node 5 (700 m), 10 m along it: 550 m, out of reach. Point 1 is 400 m from its node."""
    rows = _run(
        monkeypatch,
        [100.0, 400.0, 100.0, 100.0, 100.0, 700.0],
        endpoints={0: (0, 5, 450.0, 10.0)},
    )
    assert rows[CELL_A.id].value == 50.0
    assert rows[CELL_B.id].value == 100.0


def test_the_threshold_is_inclusive_and_the_soft_score_is_a_mean_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _run(monkeypatch, [500.0, 500.0001, 500.0, 500.0, 500.0, 0.0])
    assert rows[CELL_A.id].value == 50.0
    soft = _run(
        monkeypatch,
        [500.0] * 6,
        params=GridAccessibilityParams(scoring="soft_threshold"),
    )
    assert soft[CELL_A.id].value == pytest.approx(
        50.0
    )  # 1 / (1 + e^0) at the threshold


def test_a_category_nobody_reaches_has_no_value_in_any_cell_under_the_nan_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _run(monkeypatch, [INF] * 6)
    assert set(rows) == {CELL_A.id, CELL_B.id}
    for row in rows.values():
        assert row.value is None and row.quality_flag == "null"
        assert row.lineage_json["reason"] == "category_unreachable_everywhere"
    missing = _run(monkeypatch, [INF] * 6, found=False)
    assert {r.lineage_json["reason"] for r in missing.values()} == {
        "no_destination_in_aoi"
    }


def test_a_category_nobody_reaches_scores_zero_when_the_methodology_says_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    zero = dataclasses.replace(LEGACY, absent_category_score="zero")
    rows = _run(monkeypatch, [INF] * 6, policy=zero)
    assert {row.value for row in rows.values()} == {0.0}


def test_public_transport_is_the_mean_of_the_per_point_maximum_not_the_maximum_of_two_means() -> (
    None
):
    """A cell of two points: the first has a stop of the one source in reach, the second a stop
    of the other. Each source's cell mean is 50, their maximum 50; the points' maxima are 1 and 1."""
    cell_a, cell_b = uuid4(), uuid4()
    legacy = grid_access_pt_any(
        SimpleNamespace(methodology=LEGACY),
        {
            "osm": {cell_a: 50.0, cell_b: 100.0},
            "gtfs": {cell_a: 50.0, cell_b: 0.0},
            "sp_pt_any": {cell_a: 1.0, cell_b: 2 / 3},
        },
        None,
    )
    assert dict(zip(legacy.feature_ids, legacy.values, strict=True)) == {
        cell_a: 100.0,
        cell_b: 2 / 3 * 100.0,
    }


METHODOLOGIES = ["legacy_v0", "legacy_v4_16"]


def run_grid_score(
    monkeypatch: pytest.MonkeyPatch, methodology: str, points: dict[str, list[float]]
) -> dict[str, float | None]:
    """Cell name -> value of the kernel, for sample points at ``points`` distances
    in cells A, B and C (C may hold none)."""
    cells = {"A": CELL_A, "B": CELL_B, "C": CELL_EMPTY}
    centre = {"A": 0.5, "B": 1.5, "C": 2.5}
    placed = [((centre[name], 0.5), d) for name, ds in points.items() for d in ds]
    rows = _run(
        monkeypatch,
        [d for _p, d in placed],
        policy=resolve_methodology(methodology),
        points_xy=[p for p, _d in placed],
    )
    by_id = {cell.id: name for name, cell in cells.items()}
    return {by_id[fid]: row.value for fid, row in rows.items()}


@pytest.mark.parametrize("methodology", METHODOLOGIES)
def test_square_is_mean_of_its_sample_points(
    monkeypatch: pytest.MonkeyPatch, methodology: str
) -> None:
    rows = run_grid_score(monkeypatch, methodology, {"A": [100, 900], "B": [300]})
    assert rows == {"A": 50.0, "B": 100.0}


@pytest.mark.parametrize("methodology", METHODOLOGIES)
def test_square_without_sample_point_has_no_value(
    monkeypatch: pytest.MonkeyPatch, methodology: str
) -> None:
    rows = run_grid_score(monkeypatch, methodology, {"A": [100]})
    assert "C" not in rows
    assert rows == {"A": 100.0}
