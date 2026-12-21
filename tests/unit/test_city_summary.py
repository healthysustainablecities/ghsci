"""The Overview's city summary: which results it shows, read where, against what."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest

from ghsci.api.city_summary import city_figures, heat_window_of
from ghsci.api.indicator_service import IndicatorListItem
from ghsci.indicators.builtins.walkability_benchmark import load_25city_reference
from ghsci.storage.ids import FeatureId

_REGION = FeatureId(uuid4())
_BUFFER = FeatureId(uuid4())


def _item(
    slug: str, *, grain: str = "region", computed: bool = True, day: int = 1
) -> IndicatorListItem:
    return IndicatorListItem(
        slug=slug,
        name=slug,
        description=None,
        category=None,
        result_grain=grain,
        computation_kind="aggregation",
        value_type="numeric",
        unit=None,
        execution_order=0,
        computed=computed,
        result_set_id=uuid4() if computed else None,
        completed_at=datetime(2026, 10, day, tzinfo=UTC) if computed else None,
    )


@pytest.mark.unit
def test_region_results_at_the_analysis_region_with_the_reports_reference() -> None:
    access = _item("pop_pct_access_500m_convenience_score", day=9)
    population = _item("region_population", day=8)
    grid = _item("pct_access_500m_convenience_score", grain="grid_cell")
    unpublished = _item("region_area_sqkm", computed=False)
    empty = _item("intersections_per_sqkm")
    values: dict[UUID, dict[FeatureId, float | None]] = {
        # The buffer region's value must not stand in for the city's.
        access.result_set_id: {_BUFFER: 12.0, _REGION: 78.4},  # type: ignore[dict-item]
        population.result_set_id: {_REGION: 873_400.0},  # type: ignore[dict-item]
        grid.result_set_id: {_REGION: 1.0},  # type: ignore[dict-item]
        empty.result_set_id: {_REGION: None, _BUFFER: 3.0},  # type: ignore[dict-item]
    }

    summary = city_figures(
        [access, population, grid, unpublished, empty],
        values.__getitem__,
        {_REGION},
        "legacy_v4_16",
    )

    assert [(f.slug, f.value) for f in summary.figures] == [
        ("pop_pct_access_500m_convenience_score", 78.4),
        ("region_population", 873_400.0),
    ]
    # The same 25-city percentiles the report's access profile draws.
    expected = load_25city_reference().access["pop_pct_access_500m_convenience_score"]
    reference = summary.figures[0].reference
    assert reference is not None
    assert (reference.p25, reference.p50, reference.p75) == (
        expected.p25,
        expected.p50,
        expected.p75,
    )
    assert summary.figures[1].reference is None
    assert summary.computed_at == datetime(2026, 10, 9, tzinfo=UTC)
    assert summary.methodology == "legacy_v4_16"


@pytest.mark.unit
def test_nothing_computed_is_an_empty_summary() -> None:
    summary = city_figures([_item("region_population", computed=False)], dict, None)
    assert summary.figures == []
    assert summary.computed_at is None


class _Feature:
    def __init__(self, attributes_json: object) -> None:
        self.attributes_json = attributes_json


@pytest.mark.unit
def test_heat_window_is_first_and_last_day_of_the_season() -> None:
    feature = _Feature({"window": ["2026-05-01", "2026-09-01"]})
    assert heat_window_of([feature]) == (date(2026, 5, 1), date(2026, 8, 31))
    assert city_figures(
        [], dict, None, heat_window=(date(2026, 5, 1), date(2026, 8, 31))
    ).heat_window == (
        date(2026, 5, 1),
        date(2026, 8, 31),
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "features",
    [
        [],
        [_Feature(None)],
        [_Feature({})],
        [_Feature({"window": ["x", "y"]})],
        [_Feature({"window": ["2026-05-01"]})],
        [_Feature({"window": ["2026-09-01", "2026-05-01"]})],
    ],
)
def test_heat_window_missing_or_malformed_is_none(features: list[_Feature]) -> None:
    assert heat_window_of(features) is None
    assert city_figures([], dict, None).heat_window is None
