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
    _point_mean_kernel,
    _points_in_areas,
    _read_cell_shares,
    _weighted_mean,
    compute_area_green_cover,
    compute_area_grid_cell_count,
    compute_area_population,
    compute_area_sample_point_count,
    compute_area_sqkm,
)
from ghsci.indicators.methodology import resolve_methodology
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


WHOLE = _ctx(population_border_cells="whole")
"""The planar rule: the arithmetic below needs no stored shares."""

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
    shares = _read_cell_shares(WHOLE, _inputs())
    assert shares == {NEAR.id: {WEST.id: 1.0, EAST.id: 0.5}, FAR.id: {EAST.id: 0.5}}

    means = _by_area(_weighted_mean(WHOLE, _inputs(), None))
    assert means[NEAR.id] == pytest.approx((10 * 100 + 40 * 100) / 200)
    assert means[FAR.id] == pytest.approx(40.0)


def test_tiled_areas_count_every_person_once() -> None:
    people = _by_area(compute_area_population(WHOLE, _inputs(), None))
    assert people == {NEAR.id: 200.0, FAR.id: 100.0}
    assert sum(people.values()) == 300.0


def test_one_area_over_all_cells_is_the_plain_population_weighted_mean() -> None:
    whole = _feature(box(0, 0, 2, 1))
    means = _by_area(_weighted_mean(WHOLE, _inputs(areas=[whole]), None))
    assert means[whole.id] == pytest.approx((10 * 100 + 40 * 200) / 300)


def test_overlapping_areas_each_count_the_cell() -> None:
    other = _feature(box(0, 0, 1, 1))
    people = _by_area(
        compute_area_population(WHOLE, _inputs(areas=[NEAR, other]), None)
    )
    assert people == {NEAR.id: 200.0, other.id: 100.0}


def test_a_cell_only_touching_an_area_is_not_in_it() -> None:
    touching = _feature(box(2, 0, 3, 1))
    assert _read_cell_shares(WHOLE, _inputs(areas=[touching])) == {}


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
    assert max(_read_cell_shares(WHOLE, inputs)[feature.id].values()) == 1.0
    people = _by_area(compute_area_population(WHOLE, inputs, None))
    assert people[feature.id] == pytest.approx(500.0)


def test_a_reordered_set_of_cells_gives_the_same_bits() -> None:
    forward = _by_area(_weighted_mean(WHOLE, _inputs(), None))
    shuffled = _inputs(cells=[EAST, WEST], areas=[FAR, NEAR])
    assert _by_area(_weighted_mean(WHOLE, shuffled, None)) == forward
    assert list(_read_cell_shares(WHOLE, shuffled)) == list(
        _read_cell_shares(WHOLE, _inputs())
    )


def test_the_overlaps_run_once_per_scenario_across_the_slugs() -> None:
    cache = RunScopedArtifactCache()
    ctx = SimpleNamespace(
        methodology=WHOLE.methodology, shared_artifacts=cache, scenario_id=None
    )
    first = _read_cell_shares(ctx, _inputs())
    assert _read_cell_shares(ctx, _inputs()) is first
    other = SimpleNamespace(
        methodology=WHOLE.methodology, shared_artifacts=cache, scenario_id=uuid4()
    )
    assert _read_cell_shares(other, _inputs()) is not first


def test_missing_population_is_refused_not_counted_as_nobody() -> None:
    inputs = _inputs(people={WEST.id: 100.0})
    with pytest.raises(PreconditionFailedError, match="no population observation"):
        list(compute_area_population(WHOLE, inputs, None))
    with pytest.raises(PreconditionFailedError, match="no population observation"):
        list(_weighted_mean(WHOLE, inputs, None))


def test_a_cell_without_a_value_stays_in_the_denominator_only_under_legacy() -> None:
    inputs = _inputs(value={WEST.id: 10.0, EAST.id: None})
    assert _by_area(_weighted_mean(WHOLE, inputs, None))[NEAR.id] == pytest.approx(10.0)
    legacy = _ctx(
        population_border_cells="whole", regional_mean_missing_cells="count_weight"
    )
    assert _by_area(_weighted_mean(legacy, inputs, None))[NEAR.id] == pytest.approx(
        10 * 100 / 200
    )


def test_whole_gives_areas_the_planar_share() -> None:
    whole = _ctx(population_border_cells="whole")
    assert _by_area(compute_area_population(whole, _inputs(), None)) == {
        NEAR.id: 200.0,
        FAR.id: 100.0,
    }


def test_a_row_says_how_its_border_cells_were_apportioned() -> None:
    [row, *_] = _weighted_mean(WHOLE, _inputs(), None)
    assert row.lineage_json == {
        "population_boundary_method": "cell_area_share",
        "boundary_allocation_assumption": (
            "uniform_population_distribution_within_grid_cell"
        ),
    }


def test_an_area_with_no_people_has_no_weighted_figure() -> None:
    inputs = _inputs(people={WEST.id: 0.0, EAST.id: 0.0})
    assert _by_area(_weighted_mean(WHOLE, inputs, None)) == {}


def test_a_share_of_a_cell_counts_as_a_cell_in_the_count() -> None:
    counts = _by_area(compute_area_grid_cell_count(WHOLE, _inputs(), None))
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
    assert _read_cell_shares(_ctx(), inputs) == {far.id: {EAST.id: 0.3}}
    assert _read_cell_shares(_ctx(), inputs, basis="area") == {far.id: {EAST.id: 0.2}}


def test_stored_shares_keep_only_cells_in_the_inputs() -> None:
    stranger = _feature(box(5, 5, 6, 6))
    area = _stored(box(0, 0, 1, 1), {WEST.id: 0.5, stranger.id: 0.5})
    assert _read_cell_shares(_ctx(), _inputs(areas=[area])) == {area.id: {WEST.id: 0.5}}


def test_whole_keeps_planar_rule() -> None:
    area = _stored(box(0, 0, 1.5, 1), {WEST.id: 0.3, EAST.id: 0.3})
    legacy = _ctx(population_border_cells="whole")
    for basis in ("people", "area"):
        assert _read_cell_shares(legacy, _inputs(areas=[area]), basis=basis) == {
            area.id: {WEST.id: 1.0, EAST.id: 0.5}
        }


def test_overlapping_areas_keep_their_own_shares() -> None:
    a = _stored(box(0, 0, 1, 1), {WEST.id: 0.8})
    b = _stored(box(0, 0, 1, 1), {WEST.id: 0.8})
    people = _by_area(compute_area_population(_ctx(), _inputs(areas=[a, b]), None))
    assert people == {a.id: pytest.approx(80.0), b.id: pytest.approx(80.0)}


def test_share_rule_requires_stored_shares() -> None:
    bare = _feature(box(0, 0, 1, 1))
    with pytest.raises(ValueError, match=f"custom area {bare.id} has no stored cell"):
        _read_cell_shares(_ctx(), _inputs(areas=[bare]))


def test_the_bases_do_not_share_a_cache_entry() -> None:
    area = _stored(box(0, 0, 1, 1), {WEST.id: 0.4}, {WEST.id: 0.6})
    ctx = SimpleNamespace(
        methodology=SimpleNamespace(),
        shared_artifacts=RunScopedArtifactCache(),
        scenario_id=None,
    )
    inputs = _inputs(areas=[area])
    assert _read_cell_shares(ctx, inputs)[area.id][WEST.id] == 0.4
    assert _read_cell_shares(ctx, inputs, basis="area")[area.id][WEST.id] == 0.6


def test_grid_cell_count_is_geometric_not_populated() -> None:
    area = _stored(box(0, 0, 2, 1), {WEST.id: 1.0}, {WEST.id: 1.0, EAST.id: 1.0})
    rows = list(compute_area_grid_cell_count(_ctx(), _inputs(areas=[area]), None))
    assert [r.value for r in rows] == [2]


def test_stored_shares_are_capped_at_one() -> None:
    area = _stored(box(0, 0, 1, 1), {WEST.id: 1.0000000000000002})
    assert _read_cell_shares(_ctx(), _inputs(areas=[area])) == {area.id: {WEST.id: 1.0}}


# --- Points belong to one boundary (ADR 0021) ---


def test_sample_point_on_shared_edge_is_in_both() -> None:
    a, b = _feature(box(0, 0, 1, 1)), _feature(box(1, 0, 2, 1))
    inputs = {
        "areas": [a, b],
        "points": _points([(1.0, 0.5)]),
        "network": _network(),
    }
    found = _by_area(compute_area_sample_point_count(None, inputs, None))
    assert found == {a.id: 1, b.id: 1}


def test_sample_point_on_shared_edge_is_in_both_averages() -> None:
    """A sample point on the edge two areas share is in both areas' means, under
    every methodology: a mean is not a count to add up."""
    a, b = _feature(box(0, 0, 1, 1)), _feature(box(1, 0, 2, 1))
    points = _points([(1.0, 0.5), (0.5, 0.5), (1.5, 0.5)])
    edge, west, east = points.ids
    inputs = {
        "areas": [a, b],
        "points": points,
        "network": _network(),
        "value": {edge: 10.0, west: 20.0, east: 40.0},
    }
    for version in ("legacy_v0", "legacy_v4_16"):
        ctx = SimpleNamespace(
            methodology=resolve_methodology(version),
            shared_artifacts=None,
            scenario_id=None,
        )
        means = _by_area(_point_mean_kernel(1.0)(ctx, inputs, None))
        assert means == {a.id: 15.0, b.id: 25.0}, version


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


def test_area_counts_ignore_methodology(monkeypatch: Any) -> None:
    """An intersection or a destination on the edge two areas share counts once,
    under the GHSCI method and under legacy GHSCI 4.16 alike."""
    from ghsci.indicators.builtins import custom_areas
    from ghsci.indicators.builtins.custom_areas import _dest_count_kernel

    a, b = _feature(box(0, 0, 1, 1)), _feature(box(1, 0, 2, 1))
    edge = np.array([[1.0, 0.5]])
    monkeypatch.setattr(
        custom_areas, "_network_intersection_points", lambda *_: (edge, "EPSG:4326")
    )
    params = SimpleNamespace(intersection_count_tolerance_m=12)
    inputs = {
        "areas": [a, b],
        "network": _network(),
        "destinations": _destinations([(1.0, 0.5)]),
    }
    for version in ("legacy_v0", "legacy_v4_16"):
        ctx = SimpleNamespace(
            methodology=resolve_methodology(version),
            shared_artifacts=None,
            scenario_id=None,
        )
        intersections = custom_areas.compute_area_intersection_count(
            ctx, inputs, params
        )
        assert sum(row.value for row in intersections) == 1, version
        destinations = _dest_count_kernel("park")(ctx, inputs, None)
        assert sum(row.value for row in destinations) == 1, version


def _area_counts(monkeypatch: Any, areas: list[Any], xy: list[Any]) -> list[Any]:
    """``(destination counts, intersection counts)`` per area, in area order, for
    points ``xy`` as both destinations and intersections."""
    from ghsci.indicators.builtins import custom_areas
    from ghsci.indicators.builtins.custom_areas import _dest_count_kernel

    monkeypatch.setattr(
        custom_areas,
        "_network_intersection_points",
        lambda *_: (np.array(xy, dtype=float), "EPSG:4326"),
    )
    monkeypatch.setattr(custom_areas, "_intersection_rule", lambda _ctx: None)
    inputs = {"areas": areas, "network": _network(), "destinations": _destinations(xy)}
    params = SimpleNamespace(intersection_count_tolerance_m=12)
    destinations = _by_area(_dest_count_kernel("park")(None, inputs, None))
    intersections = _by_area(
        custom_areas.compute_area_intersection_count(None, inputs, params)
    )
    return [
        [destinations[a.id] for a in areas],
        [intersections[a.id] for a in areas],
    ]


def test_nested_file_counts_edges_in_every_area(monkeypatch: Any) -> None:
    """A district and its two barrios: a point on a barrio's edge counts in every area
    that touches it, so each barrio and the district count their own edges."""
    areas = [
        _feature(box(0, 0, 2, 1), file_overlaps=True),
        _feature(box(0, 0, 1, 1), file_overlaps=True),
        _feature(box(1, 0, 2, 1), file_overlaps=True),
    ]
    xy = [(1.0, 0.5), (0.0, 0.5), (0.5, 0.5)]
    assert _area_counts(monkeypatch, areas, xy) == [[3, 3, 1], [3, 3, 1]]


def test_tiling_file_counts_each_point_once(monkeypatch: Any) -> None:
    areas = [
        _feature(box(0, 0, 1, 1), file_overlaps=False),
        _feature(box(1, 0, 2, 1), file_overlaps=False),
    ]
    destinations, intersections = _area_counts(monkeypatch, areas, [(1.0, 0.5)])
    assert sum(destinations) == 1
    assert sum(intersections) == 1


def test_area_green_cover_reads_the_area_observation() -> None:
    """100 × the area's own ``green_share`` (GreennessLoader measures each area on the
    pixels, ADR 0021); an area no longer current gets no row."""
    near, far, gone = (_feature(box(0, 0, 1, 1)) for _ in range(3))
    inputs = {"areas": [near, far], "green": {near.id: 0.25, gone.id: 0.5}}
    batch = compute_area_green_cover(WHOLE, inputs, None)
    assert batch.feature_ids == [near.id]
    assert batch.values == [pytest.approx(25.0)]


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
            WHOLE,
            _inputs(
                areas=[whole],
                value={WEST.id: 1.0, EAST.id: -1.0},
                people={WEST.id: 3.0, EAST.id: 1.0},
            ),
            None,
        )
    )
    assert means[whole.id] == pytest.approx(0.5)


def test_share_lineage_matches_the_region_schema() -> None:
    from ghsci.indicators._weights import population_boundary_lineage

    area = _stored(box(0, 0, 1, 1), {WEST.id: 1.0})
    inputs = _inputs(areas=[area])
    [row] = compute_area_population(_ctx(), inputs, None)
    assert row.lineage_json == population_boundary_lineage("share")
    inputs = _inputs(areas=[area], value={WEST.id: 10.0, EAST.id: None})
    kept = _ctx(regional_mean_missing_cells="count_weight")
    [row] = _weighted_mean(kept, inputs, None)
    assert row.lineage_json == population_boundary_lineage(
        "share", missing_cells="count_weight"
    )
    [row] = _weighted_mean(_ctx(), inputs, None)
    assert "cells_without_a_value" not in row.lineage_json


def test_z_twin_ignores_null_cells_under_count_weight() -> None:
    from ghsci.indicators.builtins.composites import _Z_COMPONENTS
    from ghsci.indicators.builtins.custom_areas import _build_z_weighted

    [daily] = [z for z in _Z_COMPONENTS if z.base_slug == "local_daily_living"]
    spec, kernel = _build_z_weighted(daily)
    assert spec["slug"] == "area_pop_z_local_daily_living"
    assert spec["name"] == (
        "Population-weighted daily living amenities relative to 25 cities, "
        "per custom area"
    )
    inputs = _inputs(value={WEST.id: 10.0, EAST.id: None})
    legacy = _ctx(
        population_border_cells="whole", regional_mean_missing_cells="count_weight"
    )
    [row, *_] = kernel(legacy, inputs, None)
    assert row.feature_id == NEAR.id
    assert row.value == pytest.approx(10.0)
    assert "cells_without_a_value" not in row.lineage_json


def test_whole_computes_planar_shares_once(monkeypatch: Any) -> None:
    from ghsci.indicators.builtins import custom_areas

    calls = []
    real = custom_areas.cell_polygons
    monkeypatch.setattr(
        custom_areas,
        "cell_polygons",
        lambda *a, **k: calls.append(1) or real(*a, **k),
    )
    cache = RunScopedArtifactCache()
    ctx = SimpleNamespace(
        methodology=WHOLE.methodology, shared_artifacts=cache, scenario_id=None
    )
    _read_cell_shares(ctx, _inputs(), basis="people")
    _read_cell_shares(ctx, _inputs(), basis="area")
    assert len(calls) == 1


def test_area_all_cities_walkability_is_people_weighted() -> None:
    """Cell walkability [2, -1] with people [300, 100], wholly inside: 1.25. A cell
    without a value is left out, not read as zero."""
    import ghsci.indicators.builtins  # noqa: F401  (registers the catalog)
    from ghsci.indicators import indicator_registry
    from ghsci.indicators.builtins.custom_areas import AREA_TWINS

    [spec] = [
        s
        for s in indicator_registry.all_specs()
        if s.slug == "area_pop_all_cities_walkability"
    ]
    assert spec.inputs["value"].dependency_indicator_slug == "all_cities_walkability"
    assert spec.unit == "z_score"
    assert spec.valid_min is None and spec.valid_max is None
    assert spec.result_grain == "custom_area"
    assert "area_pop_all_cities_walkability" not in AREA_TWINS

    from ghsci.indicators.builtins import custom_areas

    kernel = custom_areas.area_pop_all_cities_walkability
    whole = _feature(box(0, 0, 2, 1))
    people = {WEST.id: 300.0, EAST.id: 100.0}
    means = _by_area(
        kernel(
            WHOLE,
            _inputs(areas=[whole], value={WEST.id: 2.0, EAST.id: -1.0}, people=people),
            None,
        )
    )
    assert means[whole.id] == pytest.approx(1.25)
    means = _by_area(
        kernel(
            WHOLE,
            _inputs(areas=[whole], value={WEST.id: 2.0, EAST.id: None}, people=people),
            None,
        )
    )
    assert means[whole.id] == pytest.approx(2.0)


def test_areas_add_up_rule() -> None:
    import math

    from ghsci.indicators.builtins.custom_areas import area_totals

    def areas_add_up(people: list[float | None], region: float | None) -> bool:
        return area_totals(people, region, None, False).adds_up

    assert areas_add_up([60.0, 40.0], 100.0) is True
    assert areas_add_up([60.0, 40.0], 100.0 * (1 + 1e-7)) is True
    assert areas_add_up([60.0, 40.0], 100.0 * (1 + 1e-5)) is False
    assert areas_add_up([60.0, None], 60.0) is False
    assert areas_add_up([60.0, math.nan], 60.0) is False
    assert areas_add_up([60.0, 40.0], 0.0) is False
    assert areas_add_up([60.0, 40.0], None) is False
    assert areas_add_up([60.0, 40.0], math.inf) is False
    assert areas_add_up([], 100.0) is False


def test_areas_population_needs_every_area_counted() -> None:
    import math

    from ghsci.indicators.builtins.custom_areas import area_totals

    def areas_population(people: list[float | None]) -> float | None:
        totals = area_totals(people, 100.0, None, False)
        assert totals.region_population == 100.0
        return totals.areas_population

    assert areas_population([60.0, 40.0]) == 100.0
    assert areas_population([60.0, None]) is None
    assert areas_population([60.0, math.nan]) is None
    assert areas_population([60.0, math.inf]) is None
    assert areas_population([]) is None


@pytest.mark.parametrize(
    ("area_people", "region", "methodology"),
    [
        ([None, None], 100.0, "legacy_v4_16"),
        ([60.0, None], 100.0, "legacy_v0"),
        ([60.0, math.nan], 100.0, "legacy_v0"),
        ([], 100.0, "legacy_v0"),
        ([60.0, 30.0], None, "legacy_v4_16"),
        ([60.0, 30.0], 0.0, "legacy_v0"),
        ([60.0, 30.0], math.inf, None),
    ],
)
@pytest.mark.parametrize("file_overlaps", [True, False])
def test_unknown_totals_are_no_shortfall(
    area_people: list[float | None],
    region: float | None,
    methodology: str | None,
    file_overlaps: bool,
) -> None:
    """Not yet computed is not a shortfall: no reason, whatever else holds."""
    from ghsci.indicators.builtins.custom_areas import area_totals

    totals = area_totals(area_people, region, methodology, file_overlaps)
    assert totals.shortfall is None
    assert totals.adds_up is False


@pytest.mark.parametrize("methodology", ["legacy_v4_16", "legacy_v0", None])
@pytest.mark.parametrize("file_overlaps", [True, False])
@pytest.mark.parametrize("areas", [3, 2])
@pytest.mark.parametrize("areas_total", [130.0, 100.0, 90.0])
def test_the_shortfall_never_contradicts_the_sign_of_the_gap(
    areas_total: float, areas: int, file_overlaps: bool, methodology: str | None
) -> None:
    """Only shared people add people: above the city's total the reason is the
    overlap when the file is flagged as overlapping, else thin slivers along shared
    edges (under the 10 m width rule, so not flagged); below it, whatever the file,
    the city's whole border cells or a partial cover; level, no reason. The flag
    decides only which sharing it was, never the side of the gap."""
    from ghsci.indicators.builtins.custom_areas import area_totals

    totals = area_totals(
        [areas_total / areas] * areas, 100.0, methodology, file_overlaps
    )
    reason = totals.shortfall
    assert totals.adds_up is (reason is None)
    if areas_total > 100.0:
        assert reason == ("overlap" if file_overlaps else "edge_slivers")
    elif areas_total < 100.0:
        assert reason == (
            "border_cells_whole" if methodology == "legacy_v4_16" else "partial"
        )
    else:
        assert reason is None


@pytest.mark.parametrize(
    ("methodology", "expected"),
    [
        ("legacy_v4_16", "border_cells_whole"),
        ("legacy_v0", "partial"),
        (None, "partial"),
    ],
)
def test_the_methodology_decides_whether_the_region_counts_its_border_cells_whole(
    methodology: str | None, expected: str
) -> None:
    """The whole shortfall rule is ``area_totals``': callers pass the methodology
    the results were computed with, none before a run."""
    from ghsci.indicators.builtins.custom_areas import area_totals

    assert area_totals([60.0, 30.0], 100.0, methodology, False).shortfall == expected
