"""Family 3 — composite walkability scores (3 sample-point indicators, 8 grid).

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
- 3.4 ``all_cities_walkability`` — grid cell: the z-score sum of the three
  grid-cell neighbourhood means against the bundled 25-city reference, legacy
  GHSCI's "walkability relative to 25 cities".
- 3.4b ``z_local_nh_population_density``, ``z_local_nh_intersection_density``,
  ``z_local_daily_living`` — grid cell: the three terms of that sum, each published
  (legacy's ``z_<column>``), generated from the same ``_Z_COMPONENTS`` table.
- 3.5 ``local_nh_{population,intersection}_density_meets_threshold`` — grid
  cell: 100 where the neighbourhood density meets the 25-city walking
  threshold (5,700 people / 100 intersections per km²), else 0; their regional
  population-weighted means (in ``_rollups``) are legacy's report shares.
- 3.6 ``all_cities_walkability_{above,below}_median`` — grid cell: 100 where
  ``all_cities_walkability`` is strictly above (below) the 25-city median, else 0;
  their regional means are legacy's ``walkability_{above,below}_median_pct``.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from ghsci.indicators._metric_labels import MetricLabel
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._kernels import (
    element_wise_max,
    element_wise_weighted_mean,
    sum_components,
    threshold_flag,
    within_city_z_sum,
    z_score_sum_against_benchmark,
)
from ghsci.indicators.builtins._params import (
    DailyLivingParams,
    WalkabilityParams,
)
from ghsci.indicators.builtins.walkability_benchmark import load_25city_reference
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultInput,
    ObservationInput,
)

# ---- 3.1: pt_any_score (element-wise max) ---------------------------


@indicator(
    publication=MetricLabel(
        label="Access to any public transport",
        summary="Any public transport stop within a 500 m walk.",
        unit_label="% with access",
        grid_unit_label="access score (0–100)",
        topic="access",
    ),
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
    result_storage="intermediate",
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
) -> IndicatorResultBatch:
    # Max over the PRESENT sources only. With GTFS absent, ``gtfs`` is an empty
    # dict (optional input) → element_wise_max over {osm} returns OSM scores;
    # with both present it is the per-feature max (legacy skipna ``max``).
    aliases: dict[str, Any] = {
        "osm": inputs.get("osm") or {},
        "gtfs": inputs.get("gtfs") or {},
    }
    present: dict[str, Any] = {alias: rows for alias, rows in aliases.items() if rows}
    return element_wise_max(present)


# ---- 3.2: daily_living (element-wise weighted mean) -----------------


@indicator(
    publication=MetricLabel(
        label="Daily living amenities nearby",
        summary="How many of food, convenience and transport are within a 500 m walk.",
        unit_label="amenities nearby (0 to 3)",
        topic="access",
    ),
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
    result_storage="intermediate",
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
) -> IndicatorResultBatch:
    if params.formula == "sum":
        # Legacy / published: unweighted sum of three binary components
        # (range 0–3). public_open_space_any + weights are ignored.
        components = {
            "fresh_food_market": inputs["fresh_food_market"],
            "convenience": inputs["convenience"],
            "pt_any": inputs["pt_any"],
        }
        if ctx.methodology.absent_category_score == "nan":
            # A score nobody could earn (its category is out of reach of every sample
            # point) is NaN, and legacy's ``sum(axis=1)`` skips NaN: the other scores
            # still add up.
            components = {alias: rows for alias, rows in components.items() if rows}
        return sum_components(components)
    return element_wise_weighted_mean(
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
    publication=MetricLabel(
        label="Walkability",
        summary="Density, street connectivity and daily living combined. 0 is this city's average.",
        unit_label="relative score",
        topic="walkability",
    ),
    slug="sp_walkability_index",
    name="Sample-point walkability index (z-score sum)",
    description=(
        "Sum of z-scores of three components (pop_density + "
        "intersection_density + daily_living). Published default "
        "``within_city``: z vs THIS city's own sample-point mean/sd. "
        "``benchmark`` (opt-in): z vs the bundled 25-city Boeing et al. (Lancet "
        "Global Health 2022) reference, read as observations on a singleton "
        "'benchmark' feature."
    ),
    category="walkability",
    version="1",
    computation_kind="composite",
    result_grain="sample_point",
    result_storage="intermediate",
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
) -> IndicatorResultBatch:
    component_rows = {
        "pop_density": inputs["pop_density"],
        "intersection_density": inputs["intersection_density"],
        "daily_living": inputs["daily_living"],
    }
    if params.reference == "within_city":
        # Legacy / published: z vs this city's own mean/sd; no benchmark read.
        return within_city_z_sum(
            component_rows,
            component_aliases=dict(params.component_aliases),
        )
    return z_score_sum_against_benchmark(
        component_rows,
        benchmark_obs=inputs["benchmark"],
        component_aliases=dict(params.component_aliases),
    )


# ---- 3.4: all_cities_walkability (grid; z-score sum vs the 25 cities) --


class _ZComponent(NamedTuple):
    """One term of ``all_cities_walkability``: a grid indicator standardised against
    the 25-city reference."""

    component: str
    """Key of the benchmark observation, and the input alias it is read under."""
    base_slug: str
    """The grid indicator it standardises; legacy names the term ``z_<base_slug>``."""
    publication: MetricLabel


# In legacy's summation order (indicators.yml ``report.walkability.ghscic_reference``).
# The one table both ``all_cities_walkability`` and its published terms read.
_Z_COMPONENTS: tuple[_ZComponent, ...] = (
    _ZComponent(
        "pop_density",
        "local_nh_population_density",
        MetricLabel(
            label="Neighbourhood population density relative to 25 cities",
            summary="People per km² nearby, against the average of 25 cities worldwide.",
            unit_label="relative score",
            topic="walkability",
        ),
    ),
    _ZComponent(
        "intersection_density",
        "local_nh_intersection_density",
        MetricLabel(
            label="Neighbourhood street connectivity relative to 25 cities",
            summary="Street intersections nearby, against the average of 25 cities worldwide.",
            unit_label="relative score",
            topic="walkability",
        ),
    ),
    _ZComponent(
        "daily_living",
        "local_daily_living",
        MetricLabel(
            label="Daily living amenities relative to 25 cities",
            summary="Daily living amenities nearby, against the average of 25 cities worldwide.",
            unit_label="relative score",
            topic="walkability",
        ),
    ),
)

# Component name -> input alias (the same name).
_ALL_CITIES_COMPONENTS = {z.component: z.component for z in _Z_COMPONENTS}

_BENCHMARK_INPUT = ObservationInput(
    attribute_key="walkability_z_reference",
    feature_type_slug="benchmark",
)


@indicator(
    publication=MetricLabel(
        label="Walkability relative to 25 cities",
        summary="Density, street connectivity and daily living combined. 0 is the average of 25 cities worldwide.",
        unit_label="relative score",
        topic="walkability",
    ),
    slug="all_cities_walkability",
    name="Grid-cell walkability relative to 25 cities",
    description=(
        "Legacy GHSCI's walkability relative to 25 cities internationally (the "
        "spatial report's walkability map): per grid cell, the sum of the z-scores "
        "of local_nh_population_density, local_nh_intersection_density and "
        "local_daily_living against the bundled 25-city mean and sd. A cell "
        "missing any of the three has no value."
    ),
    category="walkability",
    version="1",
    computation_kind="composite",
    result_grain="grid_cell",
    value_type="numeric",
    unit="index",
    aggregation_method="weighted_mean",
    inputs={
        **{
            z.component: IndicatorResultInput(
                dependency_indicator_slug=z.base_slug, projection="values"
            )
            for z in _Z_COMPONENTS
        },
        "benchmark": _BENCHMARK_INPUT,
    },
)
def all_cities_walkability(
    _ctx: IndicatorContext,
    inputs: dict[str, Any],
    _params: Any,
) -> IndicatorResultBatch:
    return z_score_sum_against_benchmark(
        {alias: inputs[alias] for alias in _ALL_CITIES_COMPONENTS.values()},
        benchmark_obs=inputs["benchmark"],
        component_aliases=_ALL_CITIES_COMPONENTS,
    )


# ---- 3.4b: the three terms of all_cities_walkability (grid) -----------


def _build_z_component(z: _ZComponent) -> tuple[dict[str, Any], KernelBody]:
    def body(
        _ctx: IndicatorContext, inputs: dict[str, Any], _params: Any
    ) -> IndicatorResultBatch:
        # A single-term sum is the term: (value - mean) / sd, the same doubles the
        # walkability sum adds up.
        return z_score_sum_against_benchmark(
            {z.component: inputs[z.component]},
            benchmark_obs=inputs["benchmark"],
            component_aliases={z.component: z.component},
        )

    return dict(
        publication=z.publication,
        slug=f"z_{z.base_slug}",
        name=f"Grid-cell {z.base_slug} relative to 25 cities",
        description=(
            f"Legacy GHSCI's z_{z.base_slug}: the cell's {z.base_slug} standardised "
            "against the bundled 25-city mean and sd, (value - mean) / sd; one of the "
            "three terms all_cities_walkability sums. A cell without "
            f"{z.base_slug} has no value."
        ),
        category="walkability",
        version="1",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="z_score",
        aggregation_method="weighted_mean",
        inputs={
            z.component: IndicatorResultInput(
                dependency_indicator_slug=z.base_slug, projection="values"
            ),
            "benchmark": _BENCHMARK_INPUT,
        },
    ), body


_REGISTERED_Z_COMPONENTS = register_from_table(
    _Z_COMPONENTS, _build_z_component, module=__name__
)


# ---- 3.5: neighbourhoods meeting the 25-city walking thresholds (grid) --


def _meets_threshold(inputs: dict[str, Any], base_slug: str) -> IndicatorResultBatch:
    threshold = load_25city_reference().thresholds[base_slug]
    return threshold_flag(
        inputs["value"],
        relationship=threshold.relationship,
        criteria=threshold.criteria,
    )


def _threshold_flag_spec(base_slug: str, what: str) -> dict[str, Any]:
    return dict(
        scientific_resources=("ghsci.loaders.data:walkability_benchmark_25city.yaml",),
        slug=f"{base_slug}_meets_threshold",
        name=f"Grid-cell {what} meets the walking threshold",
        description=(
            f"100 where the cell's {base_slug} meets legacy GHSCI's threshold "
            "for an 80% probability of any walking for transport (Cerin et al. "
            "2022; criteria in the bundled 25-city reference), else 0. A cell "
            "with no value scores 0. The population-weighted regional mean is "
            "the share of people living in such neighbourhoods."
        ),
        category="walkability",
        version="1",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="score_0_100",
        valid_min=0.0,
        valid_max=100.0,
        aggregation_method="weighted_mean",
        inputs={
            "value": IndicatorResultInput(
                dependency_indicator_slug=base_slug, projection="values"
            )
        },
    )


@indicator(
    **_threshold_flag_spec("local_nh_population_density", "population density"),
    publication=MetricLabel(
        label="Dense enough for walking",
        summary="At least 5,700 people per km² nearby: dense enough to support walking for transport.",
        unit_label="% of people",
        grid_unit_label="meets the threshold (100) or not (0)",
        topic="walkability",
    ),
)
def local_nh_population_density_meets_threshold(
    _ctx: IndicatorContext,
    inputs: dict[str, Any],
    _params: Any,
) -> IndicatorResultBatch:
    return _meets_threshold(inputs, "local_nh_population_density")


@indicator(
    **_threshold_flag_spec("local_nh_intersection_density", "intersection density"),
    publication=MetricLabel(
        label="Connected enough for walking",
        summary="At least 100 street intersections per km² nearby: enough to support walking for transport.",
        unit_label="% of people",
        grid_unit_label="meets the threshold (100) or not (0)",
        topic="walkability",
    ),
)
def local_nh_intersection_density_meets_threshold(
    _ctx: IndicatorContext,
    inputs: dict[str, Any],
    _params: Any,
) -> IndicatorResultBatch:
    return _meets_threshold(inputs, "local_nh_intersection_density")


# ---- 3.6: walkability above / below the 25-city median (grid) ---------

# side -> (relationship, its word in the description, the summary's comparative)
_MEDIAN_SIDES = {
    "above": (">", "greater", "higher"),
    "below": ("<", "less", "lower"),
}


def _median_flag(inputs: dict[str, Any], side: str) -> IndicatorResultBatch:
    return threshold_flag(
        inputs["value"],
        relationship=_MEDIAN_SIDES[side][0],
        criteria=load_25city_reference().walkability_median,
    )


def _median_flag_spec(side: str) -> dict[str, Any]:
    _relationship, strictly, comparative = _MEDIAN_SIDES[side]
    return dict(
        publication=MetricLabel(
            label=f"Walkability {side} the 25-city median",
            summary=f"Walkability {comparative} than the median of 25 cities worldwide.",
            unit_label="% of people",
            grid_unit_label=f"{side} the median (100) or not (0)",
            topic="walkability",
        ),
        slug=f"all_cities_walkability_{side}_median",
        scientific_resources=("ghsci.loaders.data:walkability_benchmark_25city.yaml",),
        name=f"Grid-cell walkability {side} the 25-city median",
        description=(
            f"100 where the cell's all_cities_walkability is {side} the median of "
            f"the 25 reference cities (strictly {strictly}; median in the bundled "
            "25-city reference), else 0. The population-weighted regional mean is "
            "the share of people living in such neighbourhoods. A cell without "
            "all_cities_walkability (a component missing) has no flag, so it "
            "carries no weight; legacy keeps its population in the denominator."
        ),
        category="walkability",
        version="1",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="score_0_100",
        valid_min=0.0,
        valid_max=100.0,
        aggregation_method="weighted_mean",
        inputs={
            "value": IndicatorResultInput(
                dependency_indicator_slug="all_cities_walkability", projection="values"
            )
        },
    )


@indicator(**_median_flag_spec("above"))
def all_cities_walkability_above_median(
    _ctx: IndicatorContext,
    inputs: dict[str, Any],
    _params: Any,
) -> IndicatorResultBatch:
    return _median_flag(inputs, "above")


@indicator(**_median_flag_spec("below"))
def all_cities_walkability_below_median(
    _ctx: IndicatorContext,
    inputs: dict[str, Any],
    _params: Any,
) -> IndicatorResultBatch:
    return _median_flag(inputs, "below")


__all__ = [
    "all_cities_walkability",
    "all_cities_walkability_above_median",
    "all_cities_walkability_below_median",
    "local_nh_intersection_density_meets_threshold",
    "local_nh_population_density_meets_threshold",
    "sp_access_pt_any_score",
    "sp_daily_living_score",
    "sp_walkability_index",
]
