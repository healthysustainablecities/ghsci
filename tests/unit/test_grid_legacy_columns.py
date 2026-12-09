"""Tier 2 — the four columns legacy GHSCI keeps on each grid cell (S3.6).

Legacy's population grid carries ``area_sqkm``, ``pop_est``, ``intersection_count`` and
``intersections_per_sqkm`` beside the indicators (``_04_create_population_grid``): the count is a
``LEFT JOIN ... ON st_contains(cell, intersection)`` (so a cell with none holds 0, and an
intersection on a shared edge is in neither cell), the density is that count over the cell's area.
These tests pin each as a grid-cell indicator on a hand-built extract.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import shapely
from shapely.geometry import box

import ghsci.indicators.builtins.city_profile as city_profile
from ghsci.indicators import indicator_registry
from ghsci.indicators._result_writer import batch_rows
from ghsci.indicators.builtins._spatial_ops import cell_intersection_counts
from ghsci.indicators.builtins.city_profile import (
    IntersectionCountParams,
    compute_grid_area_sqkm,
    compute_grid_population,
)
from ghsci.indicators.methodology import resolve_methodology
from ghsci.roi._geometry import geodesic_area_km2

pytestmark = pytest.mark.unit

LEGACY = resolve_methodology("legacy_v4_16")
OWN = resolve_methodology("legacy_v0")


def _ctx(methodology: Any = OWN) -> Any:
    return SimpleNamespace(methodology=methodology, shared_artifacts=None)


def compute_grid_intersection_count(
    ctx: Any, inputs: dict[str, Any], params: IntersectionCountParams
) -> Any:
    """The generated count kernel (a ``city_profile`` attribute named by slug)."""
    return city_profile.grid_intersection_count(ctx, inputs, params)


def compute_grid_intersections_per_sqkm(
    ctx: Any, inputs: dict[str, Any], params: IntersectionCountParams
) -> list[Any]:
    """The density's rows: a ratio of the stored ``grid_intersection_count`` and
    ``grid_area_sqkm`` (``city_profile.RATIOS``), each computed from these inputs."""
    counts = compute_grid_intersection_count(ctx, inputs, params)
    areas = compute_grid_area_sqkm(ctx, {"cells": inputs["grid_cells"]}, None)
    return batch_rows(
        city_profile.grid_intersections_per_sqkm(
            ctx,
            {
                "count": dict(zip(counts.feature_ids, counts.values, strict=True)),
                "area": {row.feature_id: row.value for row in areas},
            },
            None,
        )
    )


def _cell(geometry: Any, **attributes: Any) -> Any:
    return SimpleNamespace(
        id=uuid4(),
        type_slug="grid_cell",
        geometry_wkb_hex=shapely.to_wkb(geometry, hex=True),
        attributes_json=attributes,
    )


# ---------------------------------------------------------------------------
# area and population
# ---------------------------------------------------------------------------


def test_a_cells_area_is_the_area_the_grid_loader_stamped() -> None:
    a, b = _cell(box(0, 0, 1, 1), area_km2=0.01), _cell(box(1, 0, 2, 1), area_km2=0.5)
    rows = list(compute_grid_area_sqkm(_ctx(), {"cells": [a, b]}, None))
    assert {row.feature_id: row.value for row in rows} == {a.id: 0.01, b.id: 0.5}


def test_a_cell_without_a_stamped_area_gets_its_geodesic_area_and_a_flat_one_is_dropped() -> (
    None
):
    footprint = box(10.0, 45.0, 10.001, 45.001)
    old, flat = _cell(footprint), _cell(box(0, 0, 1, 1), area_km2=0.0)
    (row,) = compute_grid_area_sqkm(_ctx(), {"cells": [old, flat]}, None)
    assert row.feature_id == old.id
    assert row.value == geodesic_area_km2(footprint)


def test_the_area_says_whether_it_is_planar_or_geodesic() -> None:
    cell = _cell(box(0, 0, 1, 1), area_km2=0.01)

    def method(methodology: Any) -> str:
        (row,) = compute_grid_area_sqkm(_ctx(methodology), {"cells": [cell]}, None)
        return row.lineage_json["method"]

    assert method(LEGACY) == "planar_area_in_grid_crs"
    assert method(OWN) == "geodesic_area_via_pyproj_Geod_WGS84"


def test_a_cells_population_is_its_observation_and_a_cell_without_one_has_no_row() -> (
    None
):
    a, b = uuid4(), uuid4()
    batch = compute_grid_population(_ctx(), {"pop": {a: 12.0, b: 0.0}}, None)
    assert dict(zip(batch.feature_ids, batch.values, strict=True)) == {a: 12.0, b: 0.0}
    empty = compute_grid_population(_ctx(), {"pop": {}}, None)
    assert list(empty.feature_ids) == []


# ---------------------------------------------------------------------------
# intersections
# ---------------------------------------------------------------------------

CELL_A = _cell(box(0, 0, 1, 1), area_km2=0.01)
CELL_B = _cell(box(1, 0, 2, 1), area_km2=0.02)
CELL_EMPTY = _cell(box(2, 0, 3, 1), area_km2=0.04)
CELL_FLAT = _cell(box(3, 0, 4, 1), area_km2=0.0)
# two inside A, one on the edge A shares with B (in neither), one inside B, one in no cell
POINTS = np.array([(0.5, 0.5), (0.2, 0.2), (1.0, 0.5), (1.5, 0.5), (9.0, 9.0)])


def _inputs(*cells: Any) -> dict[str, Any]:
    return {"grid_cells": list(cells), "network": []}


def _network(
    monkeypatch: pytest.MonkeyPatch, points: Any = POINTS, crs: str = "EPSG:4326"
) -> list[Any]:
    """Stand in for the network: the points its intersections are at, in ``crs``."""
    seen: list[Any] = []

    def fake(inputs: Any, tolerance_m: Any, shared: Any, candidates: Any) -> Any:
        seen.append((tolerance_m, candidates))
        return (points, crs)

    monkeypatch.setattr(city_profile, "_network_intersection_points", fake)
    return seen


def test_a_cell_counts_the_intersections_inside_it_and_an_empty_cell_holds_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _network(monkeypatch)
    batch = compute_grid_intersection_count(
        _ctx(LEGACY),
        _inputs(CELL_A, CELL_B, CELL_EMPTY),
        IntersectionCountParams(),
    )
    assert dict(zip(batch.feature_ids, batch.values, strict=True)) == {
        CELL_A.id: 2,  # the point on the shared edge is in neither cell (ST_Contains)
        CELL_B.id: 1,
        CELL_EMPTY.id: 0,
    }


def test_intersection_on_cell_edge_counted_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under the GHSCI method an intersection on the edge two cells share is in one
    of them (ADR 0021); under legacy GHSCI 4.16 in neither, as ``ST_Contains``."""
    _network(monkeypatch, points=np.array([(1.0, 0.5)]))

    def counts(methodology: Any) -> list[int]:
        batch = compute_grid_intersection_count(
            _ctx(methodology), _inputs(CELL_A, CELL_B), IntersectionCountParams()
        )
        return [int(value) for value in batch.values]

    assert sorted(counts(OWN)) == [0, 1]
    assert counts(LEGACY) == [0, 0]
    # The rule is its own field: it alone decides, in either direction.
    assert counts(replace(OWN, grid_point_ownership="legacy_predicates")) == [0, 0]
    assert sorted(counts(replace(LEGACY, grid_point_ownership="one_owner"))) == [0, 1]


def test_the_density_is_the_count_over_the_cells_area_and_a_cell_of_no_area_has_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _network(monkeypatch)
    inputs = _inputs(CELL_A, CELL_B, CELL_EMPTY, CELL_FLAT)
    counts = compute_grid_intersection_count(
        _ctx(LEGACY), inputs, IntersectionCountParams()
    )
    assert CELL_FLAT.id in counts.feature_ids  # a count needs no area
    density = compute_grid_intersections_per_sqkm(
        _ctx(LEGACY), inputs, IntersectionCountParams()
    )
    assert {row.feature_id: row.value for row in density} == {
        CELL_A.id: 2 / 0.01,
        CELL_B.id: 1 / 0.02,
        CELL_EMPTY.id: 0.0,
    }


def test_the_tolerance_and_the_candidate_rule_reach_the_intersections_and_the_lineage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _network(monkeypatch)
    params = IntersectionCountParams(intersection_count_tolerance_m=24.0)
    batch = compute_grid_intersection_count(_ctx(LEGACY), _inputs(CELL_A), params)
    assert batch.lineage_json == {"intersection_count_tolerance_m": 24.0}
    # The density divides the stored count: the tolerance is the count's lineage, and
    # the ratio carries none of its own.
    (density,) = compute_grid_intersections_per_sqkm(
        _ctx(LEGACY), _inputs(CELL_A), params
    )
    assert density.lineage_json == {}
    assert seen == [(24.0, LEGACY.intersection_candidates)] * 2


def test_without_a_network_or_a_cell_there_is_nothing_to_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(city_profile, "_network_intersection_points", lambda *a: None)
    batch = compute_grid_intersection_count(
        _ctx(), _inputs(CELL_A), IntersectionCountParams()
    )
    assert list(batch.feature_ids) == []
    assert (
        compute_grid_intersections_per_sqkm(
            _ctx(), _inputs(CELL_A), IntersectionCountParams()
        )
        == []
    )
    _network(monkeypatch)
    batch = compute_grid_intersection_count(
        _ctx(), _inputs(), IntersectionCountParams()
    )
    assert list(batch.feature_ids) == []


def test_an_intersection_a_millimetre_inside_the_exact_box_is_in_the_cell_only_under_the_methodology_that_asks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stored footprint stops at y = 10; the cell's own box (stamped by the grid loader
    in the network's CRS) at 10.001. A point between them is in the cell by legacy's polygon and
    outside it by the footprint's."""
    cell = _cell(
        box(0, 0, 10, 10),
        area_km2=0.01,
        cell_bounds_m=[0.0, 0.0, 10.0, 10.001],
        cell_bounds_crs="EPSG:4326",
    )
    _network(monkeypatch, points=np.array([(5.0, 10.0005)]))

    def count(methodology: Any) -> int:
        batch = compute_grid_intersection_count(
            _ctx(methodology), _inputs(cell), IntersectionCountParams()
        )
        return int(batch.values[0])

    assert count(LEGACY) == 1
    assert count(OWN) == 0


def test_the_counter_is_boundary_exclusive_and_copes_with_no_points() -> None:
    polygons = np.array([box(0, 0, 1, 1), box(1, 0, 2, 1)])
    assert cell_intersection_counts(
        np.array([(0.5, 0.5), (1.0, 0.5), (1.5, 0.5), (1.6, 0.5)]), polygons
    ).tolist() == [1, 2]
    assert cell_intersection_counts(np.empty((0, 2)), polygons).tolist() == [0, 0]


def test_three_columns_are_registered_in_the_families_of_their_city_figures() -> None:
    """The cell's area is the fourth column but not the map reading of the city's
    area (the study-area polygon): it stays out of that family, unpublished."""
    area = indicator_registry.get_spec("grid_area_sqkm")
    assert (
        area.result_grain,
        area.metric_family,
        area.aggregation_method,
        area.unit,
    ) == (
        "grid_cell",
        None,
        "sum",
        "km2",
    )
    expected = {
        "grid_population": ("region_population", "sum", "people"),
        "grid_intersection_count": ("intersection_count", "sum", "count"),
        "grid_intersections_per_sqkm": (
            "intersections_per_sqkm",
            "mean",
            "intersections_per_km2",
        ),
    }
    for slug, (family, aggregation, unit) in expected.items():
        spec = indicator_registry.get_spec(slug)
        assert spec.result_grain == "grid_cell"
        assert (spec.metric_family, spec.aggregation_method, spec.unit) == (
            family,
            aggregation,
            unit,
        )
