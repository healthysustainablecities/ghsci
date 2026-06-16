"""Family 3 — composite sample-point scores (3 indicators).

Per ``docs/architecture/11_INDICATOR_CATALOG.md`` Family 3 each
indicator reads upstream ``IndicatorResultInput`` rows (no
``grouped_by``: composites stay at the same grain as their inputs)
and combines them via the kernel pattern that matches its formula:

- 3.1 ``sp_access_pt_any_score`` — element-wise max of OSM-PT and
  GTFS-PT access scores (skipna: OSM-only when GTFS is absent).
- 3.2 ``sp_daily_living_score`` — published default ``sum`` of three binary
  components (fresh_food_market + convenience + pt_any, range 0–3);
  ``weighted_mean`` of four components is opt-in.
- 3.3 ``sp_walkability_index`` — published default ``within_city`` z-score sum
  (vs this city's own mean/sd); ``benchmark`` (vs the bundled 25-city
  reference) is opt-in.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ghsci.indicators.builtins._kernels import (
    element_wise_max,
    element_wise_weighted_mean,
    sum_components,
    within_city_z_sum,
    z_score_sum_against_benchmark,
)
from ghsci.indicators.builtins._params import (
    DailyLivingParams,
    WalkabilityParams,
)
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
    ObservationInput,
)

# ---- 3.1: pt_any_score (element-wise max) ---------------------------


@indicator(
    slug="sp_access_pt_any_score",
    name="Sample-point access to public transport (any source)",
    description=(
        "Composite indicator: per-sample-point max of OSM-PT and "
        "GTFS-PT access scores. Captures whichever source rates the "
        "stop higher (a sample point counts as accessible if either "
        "source has a stop within the threshold)."
    ),
    category="accessibility",
    version="1",
    computation_kind="composite",
    result_grain="sample_point",
    value_type="numeric",
    unit="score_0_1",
    valid_min=0.0,
    valid_max=1.0,
    aggregation_method="mean",
    inputs={
        "osm": IndicatorResultInput(
            dependency_indicator_slug="sp_access_pt_osm_any_score",
            projection="values",
        ),
        "gtfs": IndicatorResultInput(
            dependency_indicator_slug="sp_access_pt_gtfs_any_score",
            projection="values",
            # Optional: a no-GTFS project doesn't schedule sp_access_pt_gtfs_*,
            # so this input resolves to an empty container and pt_any falls back
            # to OSM-only (legacy skipna ``max``).
            required=False,
        ),
    },
)
def sp_access_pt_any_score(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    # Max over the PRESENT sources only. With GTFS absent, ``gtfs`` is an empty
    # dict (optional input) → element_wise_max over {osm} returns OSM scores;
    # with both present it is the per-feature max (legacy skipna ``max``).
    aliases: dict[str, Any] = {
        "osm": inputs.get("osm") or {},
        "gtfs": inputs.get("gtfs") or {},
    }
    present: dict[str, Any] = {alias: rows for alias, rows in aliases.items() if rows}
    if not present:
        return
    yield from element_wise_max(present)


# ---- 3.2: daily_living (element-wise weighted mean) -----------------


@indicator(
    slug="sp_daily_living_score",
    name="Sample-point daily living score",
    description=(
        "Daily-living composite. Published default ``sum`` of three binary "
        "components (fresh_food_market + convenience + pt_any), range 0–3. "
        "``weighted_mean`` (opt-in) is the weighted mean of four components "
        "incl. public_open_space_any; default weights equal (0.25 each), "
        "rebalanced per-project via DailyLivingParams.weights."
    ),
    category="accessibility",
    version="1",
    computation_kind="composite",
    result_grain="sample_point",
    value_type="numeric",
    # Metadata reflects the published default (``sum`` → 3 binary components,
    # range 0–3); under ``weighted_mean`` (opt-in) values land in [0, 1].
    unit="count_0_to_3",
    valid_min=0.0,
    valid_max=3.0,
    aggregation_method="mean",
    inputs={
        "fresh_food_market": IndicatorResultInput(
            dependency_indicator_slug="sp_access_fresh_food_market_score",
            projection="values",
        ),
        "convenience": IndicatorResultInput(
            dependency_indicator_slug="sp_access_convenience_score",
            projection="values",
        ),
        "pt_any": IndicatorResultInput(
            dependency_indicator_slug="sp_access_pt_any_score",
            projection="values",
        ),
        "public_open_space_any": IndicatorResultInput(
            dependency_indicator_slug="sp_access_public_open_space_any_score",
            projection="values",
        ),
    },
    parameters=DailyLivingParams,
)
def sp_daily_living_score(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: DailyLivingParams,
) -> Iterable[IndicatorResultRow]:
    if params.formula == "sum":
        # Legacy / published: unweighted sum of three binary components
        # (range 0–3). public_open_space_any + weights are ignored.
        yield from sum_components(
            {
                "fresh_food_market": inputs["fresh_food_market"],
                "convenience": inputs["convenience"],
                "pt_any": inputs["pt_any"],
            }
        )
        return
    yield from element_wise_weighted_mean(
        {
            "fresh_food_market": inputs["fresh_food_market"],
            "convenience": inputs["convenience"],
            "pt_any": inputs["pt_any"],
            "public_open_space_any": inputs["public_open_space_any"],
        },
        weights=dict(params.weights),
    )


# ---- 3.3: walkability_index (z-score sum vs benchmark) --------------


@indicator(
    slug="sp_walkability_index",
    name="Sample-point walkability index (z-score sum)",
    description=(
        "Sum of z-scores of three components (pop_density + "
        "intersection_density + daily_living). Published default "
        "``within_city``: z vs THIS city's own sample-point mean/sd. "
        "``benchmark`` (opt-in): z vs the bundled 25-city Liu et al. (Lancet "
        "Global Health 2022) reference, read as observations on a singleton "
        "'benchmark' feature."
    ),
    category="walkability",
    version="1",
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
            dependency_indicator_slug="sp_daily_living_score",
            projection="values",
        ),
        "benchmark": ObservationInput(
            attribute_key="walkability_z_reference",
            feature_type_slug="benchmark",
            # Optional: the published default (``reference="within_city"``) reads
            # no benchmark, so a project without the bootstrapped 25-city
            # reference still schedules walkability. Read only when
            # ``reference="benchmark"``.
            required=False,
        ),
    },
    parameters=WalkabilityParams,
)
def sp_walkability_index(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: WalkabilityParams,
) -> Iterable[IndicatorResultRow]:
    component_rows = {
        "pop_density": inputs["pop_density"],
        "intersection_density": inputs["intersection_density"],
        "daily_living": inputs["daily_living"],
    }
    if params.reference == "within_city":
        # Legacy / published: z vs this city's own mean/sd; no benchmark read.
        yield from within_city_z_sum(
            component_rows,
            component_aliases=dict(params.component_aliases),
        )
        return
    yield from z_score_sum_against_benchmark(
        component_rows,
        benchmark_obs=inputs["benchmark"],
        component_aliases=dict(params.component_aliases),
    )


__all__ = [
    "sp_access_pt_any_score",
    "sp_daily_living_score",
    "sp_walkability_index",
]
