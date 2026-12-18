"""Access views: the threshold, scoring and statistic chosen when the reader asks."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from ghsci.indicators.access_views import (
    AccessView,
    PointCells,
    Source,
    _as_stored,
    aggregate_view,
    cell_values,
    read_point_cells,
)
from ghsci.indicators.builtins._params import AccessScoreParams
from ghsci.indicators.builtins.grid_accessibility import GridAccessibilityParams
from ghsci.indicators.methodology import resolve_methodology
from ghsci.storage.interfaces.feature import PointFeatures
from tests.unit.test_grid_access_scores import CELL_A, CELL_B, CELL_EMPTY, INF, _run

pytestmark = pytest.mark.unit

_SHARE = AccessView(threshold_m=500, scoring="binary", statistic="share_within")
_MEDIAN = AccessView(threshold_m=500, scoring="binary", statistic="median_distance")
_BINARY = AccessScoreParams(scoring="binary", threshold_m=500)

METHODOLOGIES = ["legacy_v0", "legacy_v4_16"]


def _one_per_cell(cells: list[str]) -> PointCells:
    """One sample point in each of ``cells``."""
    return PointCells(cells, cells, np.arange(len(cells)))  # type: ignore[arg-type]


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
    ids = [f"p{i}" for i in range(len(covering))]
    return PointCells(ids, cells, np.array(covering))  # type: ignore[arg-type]


def _backend(
    ids: list[str], points_xy: list[tuple[float, float]], cells: list[Any]
) -> Any:
    """A project backend holding these sample points (in EPSG:4326, the network's
    CRS here), squares and the network sentinel naming that CRS."""
    points = PointFeatures(
        ids=ids,  # type: ignore[arg-type]
        ingestion_run_ids=[],
        x=np.array([x for x, _ in points_xy]),
        y=np.array([y for _, y in points_xy]),
        attributes={},
    )
    sentinel = SimpleNamespace(
        type_slug="network", attributes_json={"target_crs": "EPSG:4326"}
    )
    return SimpleNamespace(
        feature=SimpleNamespace(
            list_current_point_features=lambda **_: points,
            list_current_spatial_features=lambda **_: cells,
            list_current_features=lambda **_: [sentinel],
        )
    )


@pytest.mark.parametrize("methodology", METHODOLOGIES)
def test_published_view_reproduces_stored_figure(
    monkeypatch: pytest.MonkeyPatch, methodology: str
) -> None:
    """At the stored parameters, each square is the grid score's own figure: the
    kernel run on a hand-built extract, then the view over the same points, read
    into their squares by ``read_point_cells``. (The city and area figures are the
    existing kernels over these squares: ``test_access_view_exactness``.)"""
    points_xy = [(0.2, 0.5), (0.4, 0.5), (1.2, 0.5), (1.5, 0.5), (1.8, 0.5), (9, 9)]
    ids = [f"p{i}" for i in range(len(points_xy))]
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
            monkeypatch, distances, policy=policy, params=params, points_xy=points_xy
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
            [_distances([None if d == INF else d for d in distances])],
            read_point_cells(_backend(ids, points_xy, [CELL_A, CELL_B, CELL_EMPTY])),
            published=True,
            absent_category_score=policy.absent_category_score,
        )
        assert values == {fid: row.value for fid, row in stored.items()}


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
