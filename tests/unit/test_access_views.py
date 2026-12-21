"""Access views: the threshold, scoring and statistic chosen when the reader asks."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pydantic import ValidationError

from ghsci.indicators.access_views import (
    AccessView,
    PointCells,
    Source,
    _as_stored,
    _measure,
    _source_keys,
    aggregate_view,
    cell_values,
    daily_needs_distances,
    read_points,
)
from ghsci.indicators.builtins._params import AccessScoreParams
from ghsci.indicators.builtins.destinations import distance_slug, grid_access_slug
from ghsci.indicators.builtins.grid_accessibility import GridAccessibilityParams
from ghsci.indicators.methodology import resolve_methodology
from ghsci.storage.errors import PreconditionFailedError
from tests.unit.test_grid_access_scores import INF, _run, containment

pytestmark = pytest.mark.unit

_SHARE = AccessView(threshold_m=500, scoring="binary", statistic="share_within")
_MEDIAN = AccessView(threshold_m=500, scoring="binary", statistic="median_distance")
_BINARY = AccessScoreParams(scoring="binary", threshold_m=500)

METHODOLOGIES = ["legacy_v0", "legacy_v4_16"]


def _one_per_cell(cells: list[str]) -> PointCells:
    """One sample point in each of ``cells``."""
    return PointCells(cells, np.arange(len(cells)))  # type: ignore[arg-type]


def _distances(values: Any) -> Any:
    return np.array([np.nan if d is None else d for d in values], dtype=np.float64)


def _one_group(view: AccessView, distances: dict[str, float | None]) -> float | None:
    """The view of one group whose cells all hold one person, wholly inside, and
    one sample point each."""
    [value] = aggregate_view(
        {"g": list(distances)},
        cell_values(
            view,
            [Source(view.score_params(), 1500.0)],
            [_distances(distances.values())],
            _one_per_cell(list(distances)),
        ),
        dict.fromkeys(distances, 1.0),
        dict.fromkeys(distances, 1.0),
        view=view,
        horizon=1500.0,
        multiplier_attribute_key="analysis_region_overlap_fraction",
        keep_null_weights=False,
    ).values()
    return value


def test_a_destination_exactly_at_the_threshold_counts() -> None:
    assert _one_group(_SHARE, {"a": 500.0, "b": 500.0000001}) == 50.0


def test_a_cell_with_no_destination_in_reach_counts_as_no_access() -> None:
    """Its distance is null; the published score gives it 0, in the denominator."""
    assert _one_group(_SHARE, {"a": 100.0, "b": None}) == 50.0


def test_the_median_beyond_the_horizon_is_none() -> None:
    assert _one_group(_MEDIAN, {"a": 100.0, "b": None, "c": None}) is None
    # Reached, but past the horizon by the origin's leg: still "> horizon".
    assert _one_group(_MEDIAN, {"a": 100.0, "b": 1500.5, "c": 1600.0}) is None
    assert _one_group(_MEDIAN, {"a": 100.0, "b": 700.0, "c": None}) == 700.0


def test_the_median_weighs_by_people_and_share() -> None:
    [value] = aggregate_view(
        {"g": ["a", "b"]},
        {"a": 100.0, "b": 900.0},
        {"a": 10.0, "b": 10.0},
        {"a": 1.0, "b": 0.5},
        view=_MEDIAN,
        horizon=1500.0,
        multiplier_attribute_key="analysis_region_overlap_fraction",
        keep_null_weights=False,
    ).values()
    assert value == 100.0


def test_the_soft_threshold_needs_a_slope_and_the_threshold_a_floor() -> None:
    with pytest.raises(ValidationError):
        AccessView(threshold_m=500, scoring="soft_threshold", statistic="share_within")
    with pytest.raises(ValidationError):
        AccessView(threshold_m=40, scoring="binary", statistic="share_within")


def test_a_threshold_past_the_horizon_is_refused() -> None:
    view = AccessView(threshold_m=2000, scoring="binary", statistic="share_within")
    with pytest.raises(ValueError, match="horizon"):
        _one_group(view, {"a": 100.0})


def _cells(*points_per_cell: int) -> PointCells:
    """Squares ``c0, c1, ...`` holding that many points each, in order, and one
    last point in no square."""
    covering = [c for c, n in enumerate(points_per_cell) for _ in range(n)] + [-1]
    cells = [f"c{c}" for c in range(len(points_per_cell))]
    return PointCells(cells, np.array(covering))  # type: ignore[arg-type]


def _per_point(
    path: Path, ids: list[Any], cells: dict[Any, Any], distances: list[float]
) -> Any:
    """A per-point file as the snapshot writes it: ``feature_id``, ``grid_id`` (the
    stored containment edge) and the distance column, its result set's id in the
    schema metadata. Returns that result set."""
    result_set = SimpleNamespace(id=uuid4())
    table = pa.table(
        {
            "feature_id": [str(i) for i in ids],
            "grid_id": [str(cells[i]) if i in cells else None for i in ids],
            "sp_distance_convenience_m": [None if d == INF else d for d in distances],
        }
    ).replace_schema_metadata({"sp_distance_convenience_m": str(result_set.id)})
    pq.write_table(table, path)
    return result_set


@pytest.mark.parametrize("methodology", METHODOLOGIES)
def test_published_view_reproduces_stored_figure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, methodology: str
) -> None:
    """At the stored parameters, each square is the grid score's own figure: the
    kernel run on a hand-built extract, then the view over the same points read
    back from a per-point file by ``read_points``, both grouping by the stored
    containment edge. (The city and area figures are the existing kernels over these
    squares: ``test_access_view_exactness``.)"""
    points_xy = [(0.2, 0.5), (0.4, 0.5), (1.2, 0.5), (1.5, 0.5), (1.8, 0.5), (9, 9)]
    ids = [uuid4() for _ in points_xy]
    policy = resolve_methodology(methodology)
    reached = [500.0, 380.0, 450.0, 700.0, 120.0, 0.0]
    for distances, params in (
        ([100.0, 700.0, 100.0, 499.0, INF, 50.0], GridAccessibilityParams()),
        (reached, GridAccessibilityParams()),
        (
            reached,
            GridAccessibilityParams(scoring="soft_threshold", threshold_m=400),
        ),
        ([INF] * 6, GridAccessibilityParams()),
    ):
        stored = _run(
            monkeypatch,
            distances,
            policy=policy,
            params=params,
            points_xy=points_xy,
            ids=ids,
        )
        path = tmp_path / "points.parquet"
        result_set = _per_point(path, ids, containment(ids, points_xy), distances)
        point_cells, [point_distances] = read_points(
            path, {"sp_distance_convenience_m": result_set}
        )
        view = AccessView(
            threshold_m=params.threshold_m,
            scoring=params.scoring,
            slope=params.slope if params.scoring == "soft_threshold" else None,
            statistic="share_within",
        )
        values = cell_values(
            view,
            [Source(params, 2000.0)],
            [point_distances],
            point_cells,
            published=True,
            absent_category_score=policy.absent_category_score,
        )
        assert values == {fid: row.value for fid, row in stored.items()}


def test_a_per_point_file_of_another_result_set_is_refused(tmp_path: Path) -> None:
    """An analysis run rewrites the file in place: a view must not read distances
    of a result set other than the published one."""
    path = tmp_path / "points.parquet"
    ids = [uuid4()]
    _per_point(path, ids, {}, [100.0])
    with pytest.raises(PreconditionFailedError, match="current"):
        read_points(path, {"sp_distance_convenience_m": SimpleNamespace(id=uuid4())})


@pytest.mark.parametrize("methodology", METHODOLOGIES)
def test_view_moves_with_threshold(methodology: str) -> None:
    policy = resolve_methodology(methodology)
    distances = [_distances([100.0, 350.0, 800.0, None, 1400.0, 90.0])]
    cells = _cells(2, 3)

    def at(threshold_m: int) -> dict[Any, float | None]:
        view = AccessView(
            threshold_m=threshold_m, scoring="binary", statistic="share_within"
        )
        return cell_values(
            view,
            [Source(_BINARY, 2000.0)],
            distances,
            cells,
            absent_category_score=policy.absent_category_score,
        )

    low, high = at(300), at(1500)
    assert low == {"c0": 50.0, "c1": 0.0}
    assert high == {"c0": 100.0, "c1": 2 / 3 * 100.0}


@pytest.mark.parametrize("methodology", METHODOLOGIES)
def test_view_absent_category_follows_methodology(methodology: str) -> None:
    """A destination no point reaches: no value under ``legacy_v4_16``'s nan rule,
    0 under ``legacy_v0``, at any threshold, as the stored figure."""
    rule = resolve_methodology(methodology).absent_category_score
    for threshold_m in (500, 1500):
        view = AccessView(
            threshold_m=threshold_m, scoring="binary", statistic="share_within"
        )
        values = cell_values(
            view,
            [Source(_BINARY, 2000.0)],
            [_distances([None] * 6)],
            _cells(2, 3),
            absent_category_score=rule,
        )
        expected = None if methodology == "legacy_v4_16" else 0.0
        assert values == {"c0": expected, "c1": expected}


@pytest.mark.parametrize("methodology", METHODOLOGIES)
def test_view_pt_any_takes_nearer_source(methodology: str) -> None:
    """A point 400 m from an OpenStreetMap stop and 700 m from a GTFS one scores 1
    at 500 m: each point takes its better source before the square's mean, not the
    better of two square means."""
    rule = resolve_methodology(methodology).absent_category_score
    sources = [Source(_BINARY, 2000.0), Source(_BINARY, 2000.0)]
    osm = _distances([400.0, 900.0, None])
    gtfs = _distances([700.0, 300.0, None])
    values = cell_values(
        _SHARE, sources, [osm, gtfs], _cells(2), absent_category_score=rule
    )
    assert values == {"c0": 100.0}  # each source's own square mean is 50
    # A source no point reaches is left out (nan rule) or scores 0: the other
    # decides alone either way.
    alone = cell_values(
        _SHARE,
        sources,
        [osm, _distances([None] * 3)],
        _cells(2),
        absent_category_score=rule,
    )
    assert alone == {"c0": 50.0}


def test_pt_any_published_scores_each_source_at_its_own_params() -> None:
    """Published, each source keeps its stored parameters; at the reader's, both
    take the view's, and the nearer source decides."""
    osm = _distances([380.0, 460.0, None, 700.0, 120.0])
    gtfs = _distances([420.0, 300.0, 440.0, None, 900.0])
    sources = [
        Source(AccessScoreParams(scoring="binary", threshold_m=400), 1500.0),
        Source(AccessScoreParams(scoring="binary", threshold_m=450), 1500.0),
    ]
    cells = _one_per_cell(["a", "b", "c", "d", "e"])
    view = AccessView(threshold_m=400, scoring="binary", statistic="share_within")
    published = cell_values(view, sources, [osm, gtfs], cells, published=True)
    assert published == {"a": 100.0, "b": 100.0, "c": 100.0, "d": 0.0, "e": 100.0}
    chosen = cell_values(view, sources, [osm, gtfs], cells)
    assert chosen == {"a": 100.0, "b": 100.0, "c": 0.0, "d": 0.0, "e": 100.0}


def test_the_median_is_each_squares_points_median() -> None:
    values = cell_values(
        _MEDIAN,
        [Source(_BINARY, 2000.0)],
        [_distances([100.0, 300.0, 200.0, None, None, 5.0])],
        _cells(3, 2),
    )
    assert values == {"c0": 200.0, "c1": None}


def test_the_client_cannot_ask_for_the_published_method() -> None:
    """Published-ness is the caller's argument, never a view field."""
    with pytest.raises(ValidationError):
        AccessView.model_validate(
            {
                "threshold_m": 800,
                "scoring": "binary",
                "statistic": "share_within",
                "published": True,
            }
        )


@pytest.mark.parametrize(
    "slug",
    ["pop_pct_access_500m_bar_score", "area_pop_pct_access_500m_bar_score"],
)
def test_a_group_without_a_figure_stays_none(slug: str) -> None:
    """A region or area with no people or no valued cell has no share: None, never
    NaN (which no JSON carries); the others are snapped as the writer stores them."""
    figures = _as_stored(_SHARE, slug, {"a": None, "b": 100.00000000000001, "c": 40.0})
    assert figures == {"a": None, "b": 100.0, "c": 40.0}
    assert _as_stored(_SHARE, slug, {"a": None}) == {"a": None}


def test_daily_needs_point_distance_is_longest_of_three_with_nearer_stop() -> None:
    food = _distances([230.0, 100.0])
    conv = _distances([184.0, 90.0])
    osm = _distances([155.0, 700.0])
    gtfs = _distances([165.0, 300.0])
    assert daily_needs_distances(food, conv, [osm, gtfs]).tolist() == [230.0, 300.0]


def test_daily_needs_point_without_any_one_distance_has_no_result() -> None:
    one = _distances([100.0, 100.0, 100.0])
    missing = _distances([None, 100.0, 100.0])
    got = daily_needs_distances(
        missing, _distances([100.0, None, 100.0]), [_distances([100.0, 100.0, None])]
    )
    assert np.isnan(got).all()
    assert daily_needs_distances(one, one, [one]).tolist() == [100.0] * 3


def test_daily_needs_without_gtfs_uses_osm_stops_only() -> None:
    got = daily_needs_distances(
        _distances([50.0]), _distances([60.0]), [_distances([400.0])]
    )
    assert got.tolist() == [400.0]


def test_daily_needs_square_median_distance_view() -> None:
    # Two points in c0, one in c1: each square's median of the combined distances.
    combined = daily_needs_distances(
        _distances([100.0, 300.0, 50.0, 1.0]),
        _distances([200.0, 100.0, 50.0, 1.0]),
        [_distances([150.0, 500.0, 900.0, 1.0])],
    )
    values = cell_values(_MEDIAN, [Source(_BINARY, 2000.0)], [combined], _cells(2, 1))
    assert values == {"c0": 350.0, "c1": 900.0}


def _daily_needs_sets(tmp_path: Path, horizons: dict[str, float]) -> Any:
    """The result sets and per-point file of ``daily_needs``' sources: one point per
    square, the OSM and GTFS stops differing."""
    columns = {
        "fresh_food_market": [230.0, 100.0],
        "convenience": [184.0, 90.0],
        "pt_osm_any": [155.0, 700.0],
        "pt_gtfs_any": [165.0, 300.0],
    }
    sets: dict[str, Any] = {
        distance_slug(k): SimpleNamespace(
            id=uuid4(), parameters_json={"accessibility_distance_m": horizons[k]}
        )
        for k in columns
    }
    sets[grid_access_slug("fresh_food_market")] = SimpleNamespace(
        id=uuid4(),
        parameters_json={"scoring": "binary", "threshold_m": 500, "slope": None},
    )
    path = tmp_path / "per_point.parquet"
    table = pa.table(
        {"grid_id": [str(uuid4()), str(uuid4())]}
        | {distance_slug(k): v for k, v in columns.items()}
    ).replace_schema_metadata(
        {distance_slug(k): str(sets[distance_slug(k)].id) for k in columns}
    )
    pq.write_table(table, path)
    return sets, path


def test_daily_needs_reads_food_convenience_and_both_stop_sources(
    tmp_path: Path,
) -> None:
    horizons = dict.fromkeys(("fresh_food_market", "convenience"), 2000.0)
    sets, path = _daily_needs_sets(
        tmp_path, horizons | {"pt_osm_any": 1500.0, "pt_gtfs_any": 800.0}
    )
    assert _source_keys("daily_needs", sets) == [
        "fresh_food_market",
        "convenience",
        "pt_osm_any",
        "pt_gtfs_any",
    ]
    [source], [distances], _, horizon = _measure(sets, "daily_needs", path, None)
    assert distances.tolist() == [230.0, 300.0]  # the nearer stop, then the longest
    # A longest-of is known only as far as its shortest search reaches.
    assert horizon == source.horizon == 800.0
    without_gtfs = {k: v for k, v in sets.items() if k != distance_slug("pt_gtfs_any")}
    assert _source_keys("daily_needs", without_gtfs)[-1] == "pt_osm_any"
