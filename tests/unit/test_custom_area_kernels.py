"""Tier 2 — the custom-area kernels: who is in which area, and what they add up to.

Geometry runs in the network's CRS. These use EPSG:4326 as that CRS so a cell's shares
are the exact fractions a reader can work out: the unit square is one cell.
"""

from __future__ import annotations

import math
import random
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import shapely
from shapely import affinity
from shapely.geometry import box

from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators.builtins.custom_areas import (
    _cell_shares,
    _point_mean_kernel,
    _points_in_areas,
    _weighted_mean,
    compute_area_green_cover,
    compute_area_grid_cell_count,
    compute_area_population,
    compute_area_sample_point_count,
    compute_area_sqkm,
)
from ghsci.roi._geometry import geodesic_area_km2
from ghsci.spatial.geo import reproject
from ghsci.storage.errors import PreconditionFailedError
from ghsci.storage.interfaces.feature import PointFeatures

pytestmark = pytest.mark.unit


def _feature(geom: Any, **attributes: Any) -> Any:
    return SimpleNamespace(
        id=uuid4(),
        geometry_wkb_hex=shapely.to_wkb(geom, hex=True),
        attributes_json=attributes,
    )


def _network(crs: str = "EPSG:4326") -> list[Any]:
    return [SimpleNamespace(type_slug="network", attributes_json={"target_crs": crs})]


def _points(xy: list[tuple[float, float]]) -> PointFeatures:
    return PointFeatures(
        ids=[uuid4() for _ in xy],
        ingestion_run_ids=[uuid4() for _ in xy],
        x=np.array([x for x, _ in xy]),
        y=np.array([y for _, y in xy]),
        attributes={},
    )


def _ctx(**methodology: Any) -> Any:
    return SimpleNamespace(
        methodology=SimpleNamespace(**methodology),
        shared_artifacts=None,
        scenario_id=None,
    )


# Two cells side by side, the east one cut in half by the areas' shared edge.
WEST, EAST = _feature(box(0, 0, 1, 1)), _feature(box(1, 0, 2, 1))
NEAR, FAR = _feature(box(0, 0, 1.5, 1)), _feature(box(1.5, 0, 2, 1))


def _inputs(**overrides: Any) -> dict[str, Any]:
    return {
        "areas": [NEAR, FAR],
        "cells": [WEST, EAST],
        "network": _network(),
        "value": {WEST.id: 10.0, EAST.id: 40.0},
        "people": {WEST.id: 100.0, EAST.id: 200.0},
        **overrides,
    }


def _by_area(rows: Any) -> dict[Any, float]:
    return {row.feature_id: row.value for row in rows}


def test_a_straddling_cell_splits_its_people_not_its_value() -> None:
    shares = _cell_shares(None, _inputs())
    assert shares == {NEAR.id: {WEST.id: 1.0, EAST.id: 0.5}, FAR.id: {EAST.id: 0.5}}

    means = _by_area(_weighted_mean(None, _inputs(), None))
    assert means[NEAR.id] == pytest.approx((10 * 100 + 40 * 100) / 200)
    assert means[FAR.id] == pytest.approx(40.0)


def test_tiled_areas_count_every_person_once() -> None:
    people = _by_area(compute_area_population(None, _inputs(), None))
    assert people == {NEAR.id: 200.0, FAR.id: 100.0}
    assert sum(people.values()) == 300.0


def test_one_area_over_all_cells_is_the_plain_population_weighted_mean() -> None:
    whole = _feature(box(0, 0, 2, 1))
    means = _by_area(_weighted_mean(None, _inputs(areas=[whole]), None))
    assert means[whole.id] == pytest.approx((10 * 100 + 40 * 200) / 300)


def test_overlapping_areas_each_count_the_cell() -> None:
    other = _feature(box(0, 0, 1, 1))
    people = _by_area(compute_area_population(None, _inputs(areas=[NEAR, other]), None))
    assert people == {NEAR.id: 200.0, other.id: 100.0}


def test_a_cell_only_touching_an_area_is_not_in_it() -> None:
    touching = _feature(box(2, 0, 3, 1))
    assert _cell_shares(None, _inputs(areas=[touching])) == {}


def test_a_cell_inside_an_area_is_capped_at_all_of_it() -> None:
    """A rotated footprint's intersection can come out a rounding error larger than
    the footprint, and ``validated_multiplier`` refuses a share above 1."""
    rng = random.Random(0)
    area = box(-10, -10, 10, 10)
    cells = [
        _feature(
            affinity.rotate(
                box(
                    x := rng.uniform(-5, 5), y := rng.uniform(-5, 5), x + 0.01, y + 0.01
                ),
                rng.uniform(0, 90),
            )
        )
        for _ in range(500)
    ]
    footprints = shapely.from_wkb([cell.geometry_wkb_hex for cell in cells])
    raw = shapely.area(shapely.intersection(footprints, area)) / shapely.area(
        footprints
    )
    assert (raw > 1).any(), "the case this guards must occur"

    feature = _feature(area)
    inputs = _inputs(
        areas=[feature],
        cells=cells,
        people={cell.id: 1.0 for cell in cells},
    )
    assert max(_cell_shares(None, inputs)[feature.id].values()) == 1.0
    people = _by_area(compute_area_population(None, inputs, None))
    assert people[feature.id] == pytest.approx(500.0)


def test_a_reordered_set_of_cells_gives_the_same_bits() -> None:
    forward = _by_area(_weighted_mean(None, _inputs(), None))
    shuffled = _inputs(cells=[EAST, WEST], areas=[FAR, NEAR])
    assert _by_area(_weighted_mean(None, shuffled, None)) == forward
    assert list(_cell_shares(None, shuffled)) == list(_cell_shares(None, _inputs()))


def test_the_overlaps_run_once_per_scenario_across_the_slugs() -> None:
    cache = RunScopedArtifactCache()
    ctx = SimpleNamespace(methodology=None, shared_artifacts=cache, scenario_id=None)
    first = _cell_shares(ctx, _inputs())
    assert _cell_shares(ctx, _inputs()) is first
    other = SimpleNamespace(
        methodology=None, shared_artifacts=cache, scenario_id=uuid4()
    )
    assert _cell_shares(other, _inputs()) is not first


def test_missing_population_is_refused_not_counted_as_nobody() -> None:
    inputs = _inputs(people={WEST.id: 100.0})
    with pytest.raises(PreconditionFailedError, match="no population observation"):
        list(compute_area_population(None, inputs, None))
    with pytest.raises(PreconditionFailedError, match="no population observation"):
        list(_weighted_mean(None, inputs, None))


def test_a_cell_without_a_value_stays_in_the_denominator_only_under_legacy() -> None:
    inputs = _inputs(value={WEST.id: 10.0, EAST.id: None})
    assert _by_area(_weighted_mean(None, inputs, None))[NEAR.id] == pytest.approx(10.0)
    legacy = _ctx(regional_mean_missing_cells="count_weight")
    assert _by_area(_weighted_mean(legacy, inputs, None))[NEAR.id] == pytest.approx(
        10 * 100 / 200
    )


def test_whole_border_cells_are_a_region_rule_and_areas_ignore_it() -> None:
    whole = _ctx(population_border_cells="whole")
    assert _by_area(compute_area_population(whole, _inputs(), None)) == {
        NEAR.id: 200.0,
        FAR.id: 100.0,
    }


def test_a_row_says_how_its_border_cells_were_apportioned() -> None:
    [row, *_] = _weighted_mean(None, _inputs(), None)
    assert row.lineage_json == {
        "population_boundary_method": "cell_area_share",
        "boundary_allocation_assumption": (
            "uniform_population_distribution_within_grid_cell"
        ),
    }


def test_an_area_with_no_people_has_no_weighted_figure() -> None:
    inputs = _inputs(people={WEST.id: 0.0, EAST.id: 0.0})
    assert _by_area(_weighted_mean(None, inputs, None)) == {}


def test_a_share_of_a_cell_counts_as_a_cell_in_the_count() -> None:
    counts = _by_area(compute_area_grid_cell_count(None, _inputs(), None))
    assert counts == {NEAR.id: 2, FAR.id: 1}


def test_sample_points_are_read_in_the_networks_metric_crs() -> None:
    """They are stored in it, unlike every other layer: the areas move, not the points."""
    crs = "EPSG:32628"
    area = _feature(box(-15.5, 28.0, -15.4, 28.1))
    inside = reproject(shapely.Point(-15.45, 28.05), src_crs="EPSG:4326", dst_crs=crs)
    outside = reproject(shapely.Point(-15.3, 28.05), src_crs="EPSG:4326", dst_crs=crs)
    points = _points([(inside.x, inside.y), (outside.x, outside.y)])
    found = _points_in_areas(
        None, {"areas": [area], "points": points, "network": _network(crs)}
    )
    assert found == {area.id: [points.ids[0]]}


def test_a_point_on_the_edge_is_inside_as_legacy_counts_it() -> None:
    area = _feature(box(0, 0, 1, 1))
    points = _points([(1.0, 0.5)])
    inputs = {"areas": [area], "points": points, "network": _network()}
    assert _by_area(compute_area_sample_point_count(None, inputs, None)) == {area.id: 1}


def test_an_area_without_sample_points_says_zero() -> None:
    area = _feature(box(0, 0, 1, 1))
    inputs = {"areas": [area], "points": _points([]), "network": _network()}
    assert _by_area(compute_area_sample_point_count(None, inputs, None)) == {area.id: 0}


def test_access_means_are_percentages_of_the_points_with_a_value() -> None:
    area = _feature(box(0, 0, 1, 1))
    points = _points([(0.1, 0.1), (0.2, 0.2), (0.3, 0.3), (0.4, 0.4)])
    values = dict(
        zip(points.ids, [1.0, 0.0, 1.0, math.nan], strict=True),
    )
    rows = _point_mean_kernel(100.0)(
        None,
        {"areas": [area], "points": points, "network": _network(), "value": values},
        None,
    )
    assert _by_area(rows)[area.id] == pytest.approx(100 * 2 / 3)


def test_area_is_measured_as_the_region_is() -> None:
    area = _feature(box(0, 0, 0.1, 0.1), planar_area_km2=123.0, planar_area_crs="X")
    planar = _ctx(region_area="planar")
    [row] = compute_area_sqkm(planar, {"areas": [area]}, None)
    assert row.value == 123.0
    assert row.lineage_json == {
        "method": "planar_area_in_metric_crs",
        "area_crs": "X",
    }
    [row] = compute_area_sqkm(_ctx(region_area="geodesic"), {"areas": [area]}, None)
    assert row.value == pytest.approx(123.0, rel=0.01)


def _stored(
    geom: Any, people: dict[Any, float], area: dict[Any, float] | None = None
) -> Any:
    """``people``/``area`` are keyed by cell id, as the loader stores them as text."""
    return _feature(
        geom,
        cell_people_shares={str(c): s for c, s in people.items()},
        cell_area_shares={str(c): s for c, s in (area or people).items()},
    )


def test_shares_come_from_the_area_under_share() -> None:
    far = _stored(box(50, 50, 51, 51), {EAST.id: 0.3}, {EAST.id: 0.2})
    inputs = _inputs(areas=[far])
    assert _cell_shares(_ctx(), inputs) == {far.id: {EAST.id: 0.3}}
    assert _cell_shares(_ctx(), inputs, basis="area") == {far.id: {EAST.id: 0.2}}


def test_stored_shares_keep_only_cells_in_the_inputs() -> None:
    stranger = _feature(box(5, 5, 6, 6))
    area = _stored(box(0, 0, 1, 1), {WEST.id: 0.5, stranger.id: 0.5})
    assert _cell_shares(_ctx(), _inputs(areas=[area])) == {area.id: {WEST.id: 0.5}}


def test_whole_keeps_planar_rule() -> None:
    area = _stored(box(0, 0, 1.5, 1), {WEST.id: 0.3, EAST.id: 0.3})
    legacy = _ctx(population_border_cells="whole")
    for basis in ("people", "area"):
        assert _cell_shares(legacy, _inputs(areas=[area]), basis=basis) == {
            area.id: {WEST.id: 1.0, EAST.id: 0.5}
        }


def test_overlapping_areas_keep_their_own_shares() -> None:
    a = _stored(box(0, 0, 1, 1), {WEST.id: 0.8})
    b = _stored(box(0, 0, 1, 1), {WEST.id: 0.8})
    people = _by_area(compute_area_population(_ctx(), _inputs(areas=[a, b]), None))
    assert people == {a.id: pytest.approx(80.0), b.id: pytest.approx(80.0)}


def test_missing_stored_shares_fall_back_to_planar() -> None:
    stored = _stored(box(50, 50, 51, 51), {WEST.id: 0.25})
    inputs = _inputs(areas=[stored, NEAR])
    shares = _cell_shares(_ctx(), inputs)
    assert shares[stored.id] == {WEST.id: 0.25}
    assert shares[NEAR.id] == {WEST.id: 1.0, EAST.id: 0.5}
    rows = {r.feature_id: r for r in compute_area_population(_ctx(), inputs, None)}
    assert rows[stored.id].lineage_json == {
        "weight": "cell_share",
        "assumption": "uniform_population_within_source_pixel",
    }
    assert rows[NEAR.id].lineage_json == {
        "population_boundary_method": "cell_area_share",
        "boundary_allocation_assumption": (
            "uniform_population_distribution_within_grid_cell"
        ),
    }


def test_the_bases_do_not_share_a_cache_entry() -> None:
    area = _stored(box(0, 0, 1, 1), {WEST.id: 0.4}, {WEST.id: 0.6})
    ctx = SimpleNamespace(
        methodology=SimpleNamespace(),
        shared_artifacts=RunScopedArtifactCache(),
        scenario_id=None,
    )
    inputs = _inputs(areas=[area])
    assert _cell_shares(ctx, inputs)[area.id][WEST.id] == 0.4
    assert _cell_shares(ctx, inputs, basis="area")[area.id][WEST.id] == 0.6


def test_grid_cell_count_is_geometric_not_populated() -> None:
    area = _stored(box(0, 0, 2, 1), {WEST.id: 1.0}, {WEST.id: 1.0, EAST.id: 1.0})
    rows = list(compute_area_grid_cell_count(_ctx(), _inputs(areas=[area]), None))
    assert [r.value for r in rows] == [2]


def test_stored_shares_are_capped_at_one() -> None:
    area = _stored(box(0, 0, 1, 1), {WEST.id: 1.0000000000000002})
    assert _cell_shares(_ctx(), _inputs(areas=[area])) == {area.id: {WEST.id: 1.0}}


# --- Points belong to one boundary (ADR 0021) ---


def test_point_on_shared_edge_counted_once() -> None:
    from ghsci.indicators.builtins._spatial_ops import one_owner, point_owners

    left, right = box(0, 0, 1, 1), box(1, 0, 2, 1)
    polygons = np.array([left, right])
    ids = ["a", "b"]
    xy = np.array([[1.0, 0.5], [0.5, 0.5], [5.0, 5.0]])
    assert one_owner(xy, polygons, ids).tolist() == [0, 0, -1]
    # Order of the polygons does not matter, the lowest id does.
    assert one_owner(xy, polygons[::-1], ids[::-1]).tolist() == [1, 1, -1]
    assert point_owners(xy, polygons, ids).tolist() == [[0, 0], [1, 0]]


def test_point_on_shared_edge_counted_once_for_areas() -> None:
    a, b = _feature(box(0, 0, 1, 1)), _feature(box(1, 0, 2, 1))
    inputs = {
        "areas": [a, b],
        "points": _points([(1.0, 0.5)]),
        "network": _network(),
    }
    first, second = sorted([a, b], key=lambda f: str(f.id))
    found = _by_area(compute_area_sample_point_count(None, inputs, None))
    assert found == {first.id: 1, second.id: 0}


def test_point_inside_two_overlapping_areas_counts_in_both() -> None:
    a, b = _feature(box(0, 0, 2, 1)), _feature(box(1, 0, 3, 1))
    inputs = {
        "areas": [a, b],
        "points": _points([(1.5, 0.5), (0.5, 0.5)]),
        "network": _network(),
    }
    assert _by_area(compute_area_sample_point_count(None, inputs, None)) == {
        a.id: 2,
        b.id: 1,
    }


def _destinations(xy: list[tuple[float, float]]) -> PointFeatures:
    return PointFeatures(
        ids=[uuid4() for _ in xy],
        ingestion_run_ids=[uuid4() for _ in xy],
        x=np.array([x for x, _ in xy]),
        y=np.array([y for _, y in xy]),
        attributes={"category_id": ["park"] * len(xy)},
    )


def test_area_dest_counts_add_up_to_region() -> None:
    from ghsci.indicators.builtins._spatial_ops import count_in_polygon
    from ghsci.indicators.builtins.custom_areas import _dest_count_kernel

    areas = [_feature(box(i, 0, i + 1, 1)) for i in range(3)]
    xy = [(1.0, 0.5), (2.0, 0.5), (0.5, 0.5), (2.5, 0.2), (0.0, 0.0), (3.0, 1.0)]
    inputs = {"areas": areas, "network": _network(), "destinations": _destinations(xy)}
    rows = list(_dest_count_kernel("park")(None, inputs, None))
    assert sum(row.value for row in rows) == len(xy)
    region = box(0, 0, 3, 1)
    assert count_in_polygon(region, *np.array(xy).T, predicate="intersects") == len(xy)


def test_area_dest_counts_are_registered_over_the_counted_categories() -> None:
    from ghsci.indicators.builtins.custom_areas import _DEST_COUNTS
    from ghsci.indicators.builtins.destinations import COUNTED, count_slug

    assert [row.slug for row in _DEST_COUNTS] == [
        f"area_{count_slug(d.key)}" for d in COUNTED
    ]
    assert len(_DEST_COUNTS) == 9


def test_intersection_on_shared_edge_counted_once(monkeypatch: Any) -> None:
    from ghsci.indicators.builtins import custom_areas

    a, b = _feature(box(0, 0, 1, 1)), _feature(box(1, 0, 2, 1))
    points = np.array([[1.0, 0.5], [0.5, 0.5]])
    monkeypatch.setattr(
        custom_areas, "_network_intersection_points", lambda *_: (points, "EPSG:4326")
    )
    monkeypatch.setattr(custom_areas, "_intersection_rule", lambda _ctx: None)
    params = SimpleNamespace(intersection_count_tolerance_m=12)
    rows = custom_areas.compute_area_intersection_count(
        None, {"areas": [a, b], "network": _network()}, params
    )
    total = sum(row.value for row in rows)
    assert total == 2


LEGACY_4_16 = {"population_border_cells": "whole"}
"""Ruling 16: under legacy GHSCI 4.16 an area keeps ADR 0020's ``intersects``."""


def test_under_whole_a_point_on_a_shared_edge_counts_in_both_areas() -> None:
    a, b = _feature(box(0, 0, 1, 1)), _feature(box(1, 0, 2, 1))
    inputs = {
        "areas": [a, b],
        "points": _points([(1.0, 0.5), (0.5, 0.5), (5.0, 5.0)]),
        "network": _network(),
    }
    legacy = _by_area(
        compute_area_sample_point_count(_ctx(**LEGACY_4_16), inputs, None)
    )
    assert legacy == {a.id: 2, b.id: 1}
    ghsci = _by_area(compute_area_sample_point_count(_ctx(), inputs, None))
    assert sum(ghsci.values()) == 2


def test_the_two_rules_do_not_share_a_cache_entry() -> None:
    a, b = _feature(box(0, 0, 1, 1)), _feature(box(1, 0, 2, 1))
    inputs = {"areas": [a, b], "points": _points([(1.0, 0.5)]), "network": _network()}
    cache = RunScopedArtifactCache()

    def count(**methodology: Any) -> int:
        ctx = SimpleNamespace(
            methodology=SimpleNamespace(**methodology),
            shared_artifacts=cache,
            scenario_id=None,
        )
        return sum(len(v) for v in _points_in_areas(ctx, inputs).values())

    assert count() == 1
    assert count(**LEGACY_4_16) == 2


def test_under_whole_a_destination_on_a_shared_edge_counts_in_both_areas() -> None:
    from ghsci.indicators.builtins.custom_areas import _dest_count_kernel

    a, b = _feature(box(0, 0, 1, 1)), _feature(box(1, 0, 2, 1))
    inputs = {
        "areas": [a, b],
        "network": _network(),
        "destinations": _destinations([(1.0, 0.5), (1.5, 0.5)]),
    }
    kernel = _dest_count_kernel("park")
    assert _by_area(kernel(_ctx(**LEGACY_4_16), inputs, None)) == {a.id: 1, b.id: 2}
    assert sum(_by_area(kernel(_ctx(), inputs, None)).values()) == 2


def test_under_whole_an_intersection_on_a_shared_edge_counts_in_both_areas(
    monkeypatch: Any,
) -> None:
    from ghsci.indicators.builtins import custom_areas

    a, b = _feature(box(0, 0, 1, 1)), _feature(box(1, 0, 2, 1))
    points = np.array([[1.0, 0.5], [0.5, 0.5]])
    monkeypatch.setattr(
        custom_areas, "_network_intersection_points", lambda *_: (points, "EPSG:4326")
    )
    monkeypatch.setattr(custom_areas, "_intersection_rule", lambda _ctx: None)
    params = SimpleNamespace(intersection_count_tolerance_m=12)
    inputs = {"areas": [a, b], "network": _network()}
    rows = custom_areas.compute_area_intersection_count(
        _ctx(**LEGACY_4_16), inputs, params
    )
    assert _by_area(rows) == {a.id: 2, b.id: 1}
    rows = custom_areas.compute_area_intersection_count(_ctx(), inputs, params)
    assert sum(row.value for row in rows) == 2


def _green_inputs(cells: list[Any], valid: list[float | None], green: list[Any]) -> Any:
    return _inputs(
        areas=[_feature(box(0, 0, 2, 1))],
        cells=cells,
        valid={c.id: v for c, v in zip(cells, valid, strict=True) if v is not None},
        green={c.id: g for c, g in zip(cells, green, strict=True) if g is not None},
    )


def test_area_green_cover_is_a_rate_over_land() -> None:
    west = _feature(box(0, 0, 1, 1), area_km2=2.0)
    east = _feature(box(1, 0, 2, 1), area_km2=2.0)
    inputs = _green_inputs([west, east], [1.0, 0.5], [1.0, 0.0])
    (row,) = compute_area_green_cover(_ctx(), inputs, None)
    assert row.value == pytest.approx(100 * 1.0 / 1.5)


def test_area_green_cover_weights_by_the_share_of_the_cell_in_the_area() -> None:
    west = _feature(box(0, 0, 1, 1), area_km2=1.0)
    east = _feature(box(1, 0, 2, 1), area_km2=1.0)
    inputs = _green_inputs([west, east], [1.0, 1.0], [1.0, 0.0])
    inputs["areas"] = [_feature(box(0, 0, 1.5, 1))]
    (row,) = compute_area_green_cover(_ctx(), inputs, None)
    assert row.value == pytest.approx(100 * 1.0 / 1.5)


def test_area_green_cover_measures_a_cell_without_a_stamped_area() -> None:
    big = _feature(box(0, 0, 1, 1), area_km2=3.0)
    bare = _feature(box(1, 0, 1.01, 0.01))  # ~1.2 km2, geodesic
    inputs = _green_inputs([big, bare], [1.0, 1.0], [0.0, 1.0])
    (row,) = compute_area_green_cover(_ctx(), inputs, None)
    km2 = geodesic_area_km2(box(1, 0, 1.01, 0.01))
    assert row.value == pytest.approx(100 * km2 / (3.0 + km2))


def test_area_green_cover_skips_cells_without_a_clear_pixel() -> None:
    a = _feature(box(0, 0, 1, 1), area_km2=1.0)
    b = _feature(box(1, 0, 2, 1), area_km2=1.0)
    c = _feature(box(2, 0, 3, 1), area_km2=1.0)
    inputs = _green_inputs([a, b, c], [1.0, 0.0, None], [0.5, 1.0, 1.0])
    inputs["areas"] = [_feature(box(0, 0, 3, 1))]
    (row,) = compute_area_green_cover(_ctx(), inputs, None)
    assert row.value == pytest.approx(50.0)


def test_area_green_cover_has_no_value_where_no_land_was_seen() -> None:
    a = _feature(box(0, 0, 1, 1), area_km2=1.0)
    inputs = _green_inputs([a], [None], [None])
    inputs["areas"] = [_feature(box(0, 0, 1, 1))]
    assert list(compute_area_green_cover(_ctx(), inputs, None)) == []


def test_area_green_cover_skips_a_cell_with_land_but_no_green_value() -> None:
    a = _feature(box(0, 0, 1, 1), area_km2=1.0)
    b = _feature(box(1, 0, 2, 1), area_km2=1.0)
    inputs = _green_inputs([a, b], [1.0, 1.0], [0.25, None])
    (row,) = compute_area_green_cover(_ctx(), inputs, None)
    assert row.value == pytest.approx(25.0)


def test_area_z_is_weighted_mean_of_cell_z() -> None:
    """Cell z-scores [1, -1] with people [3, 1], whole shares: (3 - 1) / 4 = 0.5."""
    import ghsci.indicators.builtins  # noqa: F401  (registers the catalog)
    from ghsci.indicators import indicator_registry

    specs = {spec.slug: spec for spec in indicator_registry.all_specs()}
    for base in (
        "z_local_nh_population_density",
        "z_local_nh_intersection_density",
        "z_local_daily_living",
    ):
        spec = specs[f"area_pop_{base}"]
        assert spec.inputs["value"].dependency_indicator_slug == base
        assert spec.unit == "z_score"
        assert spec.valid_min is None
        assert spec.result_grain == "custom_area"

    whole = _feature(box(0, 0, 2, 1))
    means = _by_area(
        _weighted_mean(
            None,
            _inputs(
                areas=[whole],
                value={WEST.id: 1.0, EAST.id: -1.0},
                people={WEST.id: 3.0, EAST.id: 1.0},
            ),
            None,
        )
    )
    assert means[whole.id] == pytest.approx(0.5)
