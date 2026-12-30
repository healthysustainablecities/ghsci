"""Which metrics the Analysis map shows a distribution for, and against what."""

from __future__ import annotations

from uuid import uuid4

import pytest

from ghsci.api.indicator_service import IndicatorListItem
from ghsci.api.metric_distribution import (
    DistributionTarget,
    metric_distributions,
    yes_no_slugs,
)
from ghsci.api.workspace import _distribution, _indicator_descriptor
from ghsci.distributions import class_totals
from ghsci.indicators.builtins._kernels import grouped_population_weighted_mean
from ghsci.storage.ids import FeatureId


def test_a_distribution_goes_with_a_per_resident_city_figure_in_the_same_unit() -> None:
    """The whole list, so a metric the catalog adds or drops is noticed."""
    assert {grid: d.city_slug for grid, d in metric_distributions().items()} == {
        "local_nh_population_density": "pop_nh_pop_density",
        "local_nh_intersection_density": "pop_nh_intersection_density",
        "local_walkability": "pop_walkability",
        "local_daily_living": "pop_daily_living",
        "urban_heat_guhvi": "pop_urban_heat_guhvi",
        "urban_heat_exposure_index": "pop_urban_heat_exposure_index",
        "urban_heat_sensitivity_index": "pop_urban_heat_sensitivity_index",
        "urban_heat_adaptive_capability_index": (
            "pop_urban_heat_adaptive_capability_index"
        ),
    }


def test_targets_come_from_the_bundled_reference() -> None:
    targets = {grid: d.target for grid, d in metric_distributions().items() if d.target}
    assert targets == {
        "local_nh_population_density": DistributionTarget(
            value=5700, share_slug="pop_pct_nh_population_density_meets_threshold"
        ),
        "local_nh_intersection_density": DistributionTarget(
            value=100, share_slug="pop_pct_nh_intersection_density_meets_threshold"
        ),
    }


def test_the_target_is_the_threshold_of_the_results() -> None:
    slug = "local_nh_population_density"
    found = _distribution(slug, {slug: 4000.0})
    assert found is not None and found.target is not None
    assert found.target.value == 4000
    default = _distribution(slug, {})
    assert default is not None and default.target is not None
    assert default.target.value == 5700


def test_the_bars_agree_with_the_stored_share() -> None:
    """The bars count whole squares, the stored share only the part inside the
    city; both leave out a square with no value (``e``)."""
    a, b, c, d, e = (FeatureId(uuid4()) for _ in range(5))
    values = {a: 5700.0, b: 9000.0, c: 2000.0, d: 6000.0}
    people = {a: 100.0, b: 200.0, c: 100.0, d: 40.0, e: 50.0}
    inside = {a: 1.0, b: 1.0, c: 1.0, d: 0.9, e: 0.5}
    _, counted = class_totals(values, [5700.0], people)
    assert counted is not None
    flags = {k: 100.0 if v >= 5700 else 0.0 for k, v in values.items()}
    city = FeatureId(uuid4())
    stored = grouped_population_weighted_mean(
        {city: list(people)}, flags, people, inside
    )[city]
    assert 100 * counted[1] / sum(counted) == pytest.approx(stored, abs=0.5)


@pytest.mark.parametrize(
    ("slug", "city_slug"),
    [("local_walkability", "pop_walkability"), ("population_per_sqkm", None)],
)
def test_the_workspace_descriptor_carries_it(slug: str, city_slug: str | None) -> None:
    item = IndicatorListItem.model_construct(
        slug=slug,
        name=slug,
        description=None,
        category=None,
        result_grain="grid_cell",
        computation_kind="direct",
        value_type="numeric",
        unit=None,
        aggregation_method=None,
        result_set_id=uuid4(),
        completed_at=None,
        network_mode=None,
    )
    found = _indicator_descriptor(
        item, default_network_mode="walking", raster_url=None
    ).distribution
    assert (found.city_slug if found else None) == city_slug


def test_the_metrics_whose_squares_are_yes_or_no() -> None:
    """The whole list, so one the catalog adds or drops is noticed. The access
    scores are not in it: a square's is the average of its street points."""
    assert yes_no_slugs() == {
        "all_cities_walkability_above_median",
        "all_cities_walkability_below_median",
        "local_nh_intersection_density_meets_threshold",
        "local_nh_population_density_meets_threshold",
        "pct_urban_heat_guhvi_class_5_most_vulnerable",
        "pct_urban_heat_guhvi_measured",
    }
