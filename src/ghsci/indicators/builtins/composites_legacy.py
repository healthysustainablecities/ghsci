"""Family 3 ``__legacy`` — composite sample-point scores (3).

Per ``docs/architecture/M10_LEGACY_PARITY_PLAN.md``: legacy
composite indicators reproduce the formulas used in the published
GHSCI 25-city study (Liu et al. 2022 +
``ghsci-example/global-indicators/process/configuration/templates/indicators.yml``).

Three legacy slugs:

- ``sp_access_pt_any_score__legacy`` (3.1) — element-wise max of
  the two LEGACY public-transport access scores. Same kernel as
  the modern variant but reads from ``__legacy`` upstream slugs.

- ``sp_daily_living_score__legacy`` (3.2) — sum of three legacy
  binary access scores (fresh_food_market, convenience, pt_any).
  Range 0–3 (legacy: integer-valued).

- ``sp_walkability_index__legacy`` (3.3) — within-city z-score
  sum across three components (pop_density,
  intersection_density, daily_living). Reference is the city's
  own mean/sd, no external benchmark.

For modern variants (soft scores, weighted-mean-of-4 daily
living, fixed-benchmark walkability), see ``composites.py``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ghsci.indicators.builtins._kernels import (
    element_wise_max,
    sum_components,
    within_city_z_sum,
)
from ghsci.indicators.builtins._params_legacy import (
    DailyLivingLegacyParams,
    WalkabilityLegacyParams,
)
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
)

# ---- 3.1__legacy: pt_any (max of legacy OSM + GTFS) -----------------


@indicator(
    slug="sp_access_pt_any_score__legacy",
    name="Sample-point access to public transport, any (legacy binary)",
    description=(
        "Composite indicator (legacy v0): per-sample-point max of "
        "OSM-PT and GTFS-PT legacy binary access scores. Same "
        "element-wise-max formula as the modern variant; differs "
        "only in reading from the ``__legacy`` upstream slugs."
    ),
    category="accessibility",
    version="1-legacy",
    computation_kind="composite",
    result_grain="sample_point",
    value_type="numeric",
    unit="score_0_or_1",
    valid_min=0.0,
    valid_max=1.0,
    aggregation_method="mean",
    inputs={
        "osm": IndicatorResultInput(
            dependency_indicator_slug="sp_access_pt_osm_any_score__legacy",
        ),
        "gtfs": IndicatorResultInput(
            dependency_indicator_slug="sp_access_pt_gtfs_any_score__legacy",
        ),
    },
)
def sp_access_pt_any_score__legacy(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    yield from element_wise_max({"osm": inputs["osm"], "gtfs": inputs["gtfs"]})


# ---- 3.2__legacy: daily_living (sum of 3 legacy binary scores) -------


@indicator(
    slug="sp_daily_living_score__legacy",
    name="Sample-point daily living score (legacy sum-of-3)",
    description=(
        "Sum of three legacy binary access scores per sample point: "
        "fresh_food_market + convenience + pt_any. Range 0–3 "
        "(integer). Reproduces the legacy v0 formula from "
        "process/configuration/templates/indicators.yml. Modern "
        "variant ``sp_daily_living_score`` uses weighted mean of 4 "
        "(adds public_open_space_any) with continuous range [0, 1]."
    ),
    category="accessibility",
    version="1-legacy",
    computation_kind="composite",
    result_grain="sample_point",
    value_type="numeric",
    unit="count_0_to_3",
    valid_min=0.0,
    valid_max=3.0,
    aggregation_method="mean",
    inputs={
        "fresh_food_market": IndicatorResultInput(
            dependency_indicator_slug="sp_access_fresh_food_market_score__legacy",
        ),
        "convenience": IndicatorResultInput(
            dependency_indicator_slug="sp_access_convenience_score__legacy",
        ),
        "pt_any": IndicatorResultInput(
            dependency_indicator_slug="sp_access_pt_any_score__legacy",
        ),
    },
    parameters=DailyLivingLegacyParams,
)
def sp_daily_living_score__legacy(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: DailyLivingLegacyParams,
) -> Iterable[IndicatorResultRow]:
    yield from sum_components(
        {
            "fresh_food_market": inputs["fresh_food_market"],
            "convenience": inputs["convenience"],
            "pt_any": inputs["pt_any"],
        }
    )


# ---- 3.3__legacy: walkability_index (within-city z-sum) -------------


@indicator(
    slug="sp_walkability_index__legacy",
    name="Sample-point walkability index (legacy within-city z-sum)",
    description=(
        "Sum of within-city z-scores across three components: "
        "pop_density, intersection_density, daily_living. Each "
        "component is z-scored against the city's own mean and "
        "sample-sd (n-1 denominator), then summed. Reproduces "
        "the legacy v0 formula from "
        "_11_neighbourhood_analysis.calculate_sample_point_indicators "
        "(formula 'sum_of_z_scores'). No external benchmark — "
        "the reference is the city's own distribution."
    ),
    category="walkability",
    version="1-legacy",
    computation_kind="composite",
    result_grain="sample_point",
    value_type="numeric",
    aggregation_method="mean",
    inputs={
        "pop_density": IndicatorResultInput(
            dependency_indicator_slug="sp_local_nh_avg_pop_density",
            projection="values",
        ),
        "intersection_density": IndicatorResultInput(
            dependency_indicator_slug="sp_local_nh_avg_intersection_density",
            projection="values",
        ),
        "daily_living": IndicatorResultInput(
            dependency_indicator_slug="sp_daily_living_score__legacy",
            projection="values",
        ),
    },
    parameters=WalkabilityLegacyParams,
)
def sp_walkability_index__legacy(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: WalkabilityLegacyParams,
) -> Iterable[IndicatorResultRow]:
    yield from within_city_z_sum(
        {
            "pop_density": inputs["pop_density"],
            "intersection_density": inputs["intersection_density"],
            "daily_living": inputs["daily_living"],
        },
        component_aliases={
            "pop_density": "pop_density",
            "intersection_density": "intersection_density",
            "daily_living": "daily_living",
        },
    )


__all__ = [
    "sp_access_pt_any_score__legacy",
    "sp_daily_living_score__legacy",
    "sp_walkability_index__legacy",
]
