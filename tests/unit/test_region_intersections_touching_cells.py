"""Tier 2 — the city's intersection count as legacy GHSCI sums it (``region_intersections``, S4.4).

Legacy (``_04``) gives each cell of the population grid ``intersection_count`` = the intersections
it ``st_contains`` and the study region ``SUM(p.intersection_count)`` over the cells with
``ST_Intersects(u.geom, p.geom)``: a cell that straddles the boundary brings the intersections
in its outside part too, a cell with a sliver inside counts whole, and an intersection on the
edge two cells share is in neither. ghsci counts the points inside the region's polygon.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import shapely.geometry as sg

import ghsci.indicators.builtins.city_profile as city_profile
from ghsci.indicators._result_writer import batch_rows
from ghsci.indicators.builtins.city_profile import (
    IntersectionCountParams,
    compute_region_area_sqkm,
)
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from tests.unit.test_indicator_covariates import _feat

pytestmark = pytest.mark.unit

PARAMS = IntersectionCountParams()


def compute_intersection_count(
    ctx: Any, inputs: dict[str, Any], params: IntersectionCountParams
) -> Any:
    """The generated region count (a ``city_profile`` attribute named by slug)."""
    return city_profile.intersection_count(ctx, inputs, params)


def _density(ctx: Any, inputs: dict[str, Any]) -> tuple[Any, Any, Any]:
    """``(intersections_per_sqkm, intersection_count, region_area_sqkm)`` rows: the
    density is the ratio of the stored count and area (``city_profile.RATIOS``)."""
    (count,) = compute_intersection_count(ctx, inputs, PARAMS)
    (area,) = compute_region_area_sqkm(ctx, {"region": inputs["region"]}, None)
    (density,) = batch_rows(
        city_profile.intersections_per_sqkm(
            ctx,
            {
                "count": {count.feature_id: count.value},
                "area": {area.feature_id: area.value},
            },
            None,
        )
    )
    return density, count, area


# the region is x in [0, 0.0015]; cell B (x in [0.001, 0.002]) straddles its edge, C is outside
REGION = _feat(
    "region",
    sg.box(0.0, 0.0, 0.0015, 0.002),
    source_record_ref=REGION_SOURCE_RECORD_REF,
)
CELL_A = _feat("grid_cell", sg.box(0.0, 0.0, 0.001, 0.002))
CELL_B = _feat("grid_cell", sg.box(0.001, 0.0, 0.002, 0.002))
CELL_C = _feat("grid_cell", sg.box(0.002, 0.0, 0.003, 0.002))
#: in A, in B and the region, in B outside the region, in C
POINTS = np.array([(0.0005, 0.001), (0.0012, 0.001), (0.0018, 0.001), (0.0025, 0.001)])


def _ctx(version: str) -> Any:
    return SimpleNamespace(
        methodology=resolve_methodology(version), shared_artifacts=None
    )


def _inputs(
    overlap: dict[Any, float] | None = None,
    cells: tuple[Any, ...] = (CELL_A, CELL_B, CELL_C),
) -> dict[str, Any]:
    """C has no containment edge to the region; A is inside, B half in."""
    touching = {CELL_A.id: 1.0, CELL_B.id: 0.5} if overlap is None else overlap
    return {
        "region": [REGION],
        "network": [],
        "grid_cells": list(cells),
        "cell_overlap": {REGION.id: touching},
    }


def _network(monkeypatch: pytest.MonkeyPatch, points: Any = POINTS) -> None:
    monkeypatch.setattr(
        city_profile,
        "_network_intersection_points",
        lambda *_a: (points, "EPSG:4326"),
    )


def _count(version: str, inputs: dict[str, Any] | None = None) -> Any:
    (row,) = compute_intersection_count(_ctx(version), inputs or _inputs(), PARAMS)
    return row


def test_ghsci_counts_the_points_inside_the_region_and_legacy_those_in_the_cells_that_touch_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _network(monkeypatch)
    assert _count("legacy_v0").value == 2  # A's and B's inside the region
    assert _count("v1").value == 2
    legacy = _count("legacy_v4_16")
    assert legacy.value == 3  # ... and B's outside it; C does not touch the region
    assert legacy.lineage_json["intersections"] == "cells_touching_region"
    assert legacy.lineage_json["cells"] == 2
    assert "intersections" not in _count("legacy_v0").lineage_json


def test_a_cell_with_a_sliver_inside_counts_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The grid indicators leave out a cell with less than a tenth inside; the legacy sum does not."""
    _network(monkeypatch)
    assert _count("legacy_v4_16", _inputs({CELL_A.id: 1.0, CELL_B.id: 0.01})).value == 3


def test_a_point_on_the_edge_two_cells_share_is_in_neither(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _network(
        monkeypatch, np.array([(0.001, 0.001)])
    )  # A's and B's shared edge, inside the region
    assert _count("legacy_v0").value == 1
    assert _count("legacy_v4_16").value == 0


def test_no_cell_touching_the_region_is_no_intersections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _network(monkeypatch)
    assert _count("legacy_v4_16", _inputs({})).value == 0


def test_the_cell_is_the_exact_box_under_the_methodology_that_asks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stored footprint stops at y = 0.002; the cell's own box, stamped by the grid
    loader in the network's CRS, at 0.0020001. A point between them is in the cell by
    legacy's polygon and outside it by the footprint's."""
    cell = _feat(
        "grid_cell",
        sg.box(0.0, 0.0, 0.001, 0.002),
        attrs={
            "cell_bounds_m": [0.0, 0.0, 0.001, 0.0020001],
            "cell_bounds_crs": "EPSG:4326",
        },
    )
    _network(monkeypatch, np.array([(0.0005, 0.00200005)]))
    inputs = _inputs({cell.id: 1.0}, cells=(cell,))
    assert _count("legacy_v4_16", inputs).value == 1
    # the footprint of a methodology without exact boxes: the point is outside
    footprint = SimpleNamespace(
        methodology=dataclasses.replace(
            resolve_methodology("legacy_v4_16"), cell_bounds="footprint"
        ),
        shared_artifacts=None,
    )
    (row,) = compute_intersection_count(footprint, inputs, PARAMS)
    assert row.value == 0


def test_the_density_divides_the_same_count_by_the_planar_area(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _network(monkeypatch)
    region = _feat(
        "region",
        sg.box(0.0, 0.0, 0.0015, 0.002),
        attrs={"planar_area_km2": 2.0, "planar_area_crs": "EPSG:5635"},
        source_record_ref=REGION_SOURCE_RECORD_REF,
    )
    inputs = {**_inputs(), "region": [region]}
    inputs["cell_overlap"] = {region.id: {CELL_A.id: 1.0, CELL_B.id: 0.5}}
    row, count, area = _density(_ctx("legacy_v4_16"), inputs)
    assert row.value == 3 / 2.0
    # The density carries no lineage of its own; how the count and the area were
    # measured is on their rows.
    assert row.lineage_json == {}
    assert count.lineage_json["cells"] == 2
    assert area.lineage_json["method"] == "planar_area_in_metric_crs"
    _own, own_count, _own_area = _density(_ctx("legacy_v0"), inputs)
    assert "intersections" not in own_count.lineage_json


def test_only_legacy_v4_16_counts_by_the_cells_that_touch_the_region() -> None:
    assert {
        v: resolve_methodology(v).region_intersections
        for v in ("legacy_v0", "v1", "legacy_v4_16")
    } == {"legacy_v0": "inside", "v1": "inside", "legacy_v4_16": "touching_cells"}
