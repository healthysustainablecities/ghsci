"""Family 3 — composite walkability scores (4 sample-point indicators, 8 grid).

Per ``docs/architecture/11_INDICATOR_CATALOG.md`` Family 3 each
indicator reads upstream ``IndicatorResultInput`` rows (no
``grouped_by``: composites stay at the same grain as their inputs)
and combines them via the kernel pattern that matches its formula:

- 3.1 ``sp_access_pt_any_score`` — element-wise max of OSM-PT and
  GTFS-PT access scores (skipna: OSM-only when GTFS is absent).
- 3.2 ``sp_daily_living_score`` — published default ``sum`` of three binary
  components (fresh_food_market + convenience + pt_any, range 0–3);
  ``weighted_mean`` of four components is opt-in.
- 3.2b ``sp_all_daily_needs`` — 100 where all three of those scores are met,
  else 0; its regional mean is the share of residents with all three nearby.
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
  threshold (5,700 people / 100 intersections per km² unless the project sets
  another), else 0; their regional population-weighted means (in ``_rollups``)
  are legacy's report shares.
- 3.6 ``all_cities_walkability_{above,below}_median`` — grid cell: 100 where
  ``all_cities_walkability`` is strictly above (below) the 25-city median, else 0;
  their regional means are legacy's ``walkability_{above,below}_median_pct``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, NamedTuple, cast

from pydantic import BaseModel

from ghsci.indicators._metric_labels import Group, MetricLabel, Topic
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
    IntersectionDensityThresholdParams,
    PopulationDensityThresholdParams,
    WalkabilityParams,
)
from ghsci.indicators.builtins.destinations import score_slug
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
    slug=score_slug("pt_any"),
    name="Sample-point access to public transport (any source)",
    description=(
        "Composite indicator: per-sample-point max of OSM-PT and "
        "GTFS-PT access scores. Captures whichever source rates the "
        "stop higher (a sample point counts as accessible if either "
        "source has a stop within the threshold)."
    ),
    category=Topic.ACCESS,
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
            dependency_indicator_slug=score_slug("pt_osm_any"),
            projection="values",
        ),
        "gtfs": IndicatorResultInput(
            dependency_indicator_slug=score_slug("pt_gtfs_any"),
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
        label="Number of daily needs nearby",
        order=3,
        summary="How many of food, convenience and transport are within a 500 m walk.",
        unit_label="amenities nearby (0 to 3)",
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
    category=Topic.WALKABILITY,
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
            dependency_indicator_slug=score_slug("fresh_food_market"),
            projection="values",
        ),
        "convenience": IndicatorResultInput(
            dependency_indicator_slug=score_slug("convenience"),
            projection="values",
        ),
        "pt_any": IndicatorResultInput(
            dependency_indicator_slug=score_slug("pt_any"),
            projection="values",
        ),
        "public_open_space_any": IndicatorResultInput(
            dependency_indicator_slug=score_slug("public_open_space_any"),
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


#: The three daily needs, by the key of their access score.
_DAILY_NEEDS = ("fresh_food_market", "convenience", "pt_any")


@indicator(
    slug="sp_all_daily_needs",
    name="Sample point with all daily needs",
    description=(
        "100 where a food market, a convenience store and a public transport stop "
        "are each within the walk of its own access score, else 0. A need met "
        "nowhere in the city counts as not met. Read from the three scores and not "
        "from the daily living score, whose optional weighted mean has another range."
    ),
    category=Topic.WALKABILITY,
    version="1",
    computation_kind="composite",
    result_grain="sample_point",
    result_storage="intermediate",
    value_type="numeric",
    unit="score_0_100",
    valid_min=0.0,
    valid_max=100.0,
    aggregation_method="mean",
    inputs={
        key: IndicatorResultInput(
            dependency_indicator_slug=score_slug(key), projection="values"
        )
        for key in _DAILY_NEEDS
    },
)
def sp_all_daily_needs(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> IndicatorResultBatch:
    # Under ``absent_category_score="nan"`` a need nobody can reach has no rows.
    rows = [inputs[key] for key in _DAILY_NEEDS]
    points = sorted(set().union(*rows))
    return IndicatorResultBatch(
        feature_ids=points,
        values=[
            100.0 if all(r.get(p, 0.0) >= 1.0 for r in rows) else 0.0 for p in points
        ],
        lineage_json={},
    )


# ---- 3.3: walkability_index (z-score sum vs benchmark) --------------


@indicator(
    publication=MetricLabel(
        label="Walkability",
        short_label="Walkability index",
        order=1,
        summary="Density, street connectivity and daily living combined. 0 is this city's average.",
        unit_label="relative score",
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
    category=Topic.WALKABILITY,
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
            short_label="Population density compared",
            group=Group.COMPARED,
            order=5,
            summary="People per km² nearby, against the average of 25 cities worldwide.",
            unit_label="relative score",
        ),
    ),
    _ZComponent(
        "intersection_density",
        "local_nh_intersection_density",
        MetricLabel(
            label="Neighbourhood street connectivity relative to 25 cities",
            short_label="Street connectivity compared",
            group=Group.COMPARED,
            order=6,
            summary="Street intersections nearby, against the average of 25 cities worldwide.",
            unit_label="relative score",
        ),
    ),
    _ZComponent(
        "daily_living",
        "local_daily_living",
        MetricLabel(
            label="Daily living amenities relative to 25 cities",
            short_label="Daily living compared",
            group=Group.COMPARED,
            order=4,
            summary="Daily living amenities nearby, against the average of 25 cities worldwide.",
            unit_label="relative score",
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
        short_label="Walkability compared",
        group=Group.COMPARED,
        order=1,
        summary="Density, street connectivity and daily living combined. 0 is the average of 25 cities worldwide.",
        unit_label="relative score",
    ),
    # The 25-city comparisons are off the Analysis list unless a project asks:
    # legacy's report leaves them out too (``reference_comparison: False``).
    default_display="hidden",
    slug="all_cities_walkability",
    name="Grid-cell walkability relative to 25 cities",
    description=(
        "Legacy GHSCI's walkability relative to 25 cities internationally (the "
        "spatial report's walkability map): per grid cell, the sum of the z-scores "
        "of local_nh_population_density, local_nh_intersection_density and "
        "local_daily_living against the bundled 25-city mean and sd. A cell "
        "missing any of the three has no value."
    ),
    category=Topic.WALKABILITY,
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
        default_display="hidden",
        slug=f"z_{z.base_slug}",
        name=f"Grid-cell {z.base_slug} relative to 25 cities",
        description=(
            f"Legacy GHSCI's z_{z.base_slug}: the cell's {z.base_slug} standardised "
            "against the bundled 25-city mean and sd, (value - mean) / sd; one of the "
            "three terms all_cities_walkability sums. A cell without "
            f"{z.base_slug} has no value."
        ),
        category=Topic.WALKABILITY,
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


register_from_table(_Z_COMPONENTS, _build_z_component, module=__name__)


# ---- 3.5 + 3.6: comparisons with the 25-city reference (grid) ---------

_REFERENCE_RESOURCE = ("ghsci.loaders.data:walkability_benchmark_25city.yaml",)


class ReferenceFlag(NamedTuple):
    """A grid cell flagged 100 where its value compares with the bundled 25-city
    reference, else 0, and the regional share of people living in flagged cells (the
    population-weighted mean of the flag, generated in ``_rollups``)."""

    slug: str
    base_slug: str
    reference: Literal["threshold", "median"]
    """``threshold``: the project's walking threshold (``parameters``, by default the
    reference's, Cerin et al. 2022); ``median``: the 25-city median walkability, with
    ``relationship``."""
    relationship: str | None
    name: str
    description: str
    publication: MetricLabel
    share_slug: str
    share_name: str
    parameters: type[BaseModel] | None = None


def _threshold_flag(
    base_slug: str,
    what: str,
    share: str,
    copy: MetricLabel,
    parameters: type[BaseModel],
) -> ReferenceFlag:
    return ReferenceFlag(
        slug=f"{base_slug}_meets_threshold",
        base_slug=base_slug,
        reference="threshold",
        relationship=None,
        name=f"Grid-cell {what} meets the walking threshold",
        description=(
            f"100 where the cell's {base_slug} is at least the threshold, else 0. "
            "The default is legacy GHSCI's, for an 80% probability of any walking "
            "for transport (Cerin et al. 2022); a project can set another. A cell "
            "with no value scores 0. The population-weighted regional mean is "
            "the share of people living in such neighbourhoods."
        ),
        publication=copy,
        share_slug=f"pop_pct_{base_slug.removeprefix('local_')}_meets_threshold",
        share_name=f"Population share in neighbourhoods meeting the {share} threshold",
        parameters=parameters,
    )


def _median_flag(
    side: str, relationship: str, strictly: str, comparative: str, order: int
) -> ReferenceFlag:
    slug = f"all_cities_walkability_{side}_median"
    return ReferenceFlag(
        slug=slug,
        base_slug="all_cities_walkability",
        reference="median",
        relationship=relationship,
        name=f"Grid-cell walkability {side} the 25-city median",
        description=(
            f"100 where the cell's all_cities_walkability is {side} the median of "
            f"the 25 reference cities (strictly {strictly}; median in the bundled "
            "25-city reference), else 0. The population-weighted regional mean is "
            "the share of people living in such neighbourhoods. A cell without "
            "all_cities_walkability (a component missing) has no flag, so it "
            "carries no weight; legacy keeps its population in the denominator."
        ),
        publication=MetricLabel(
            label=f"Walkability {side} the 25-city median",
            short_label=f"{side.capitalize()} the median",
            group=Group.COMPARED,
            order=order,
            summary=f"Walkability {comparative} than the median of 25 cities worldwide.",
            unit_label="% of people",
            grid_unit_label=f"{side} the median (100) or not (0)",
        ),
        share_slug=f"pop_pct_{slug}",
        share_name=f"Population share with walkability {side} the 25-city median",
    )


REFERENCE_FLAGS: tuple[ReferenceFlag, ...] = (
    _threshold_flag(
        "local_nh_population_density",
        "population density",
        "density",
        MetricLabel(
            label="Dense enough for walking",
            group=Group.DENSITY,
            order=2,
            summary="Enough people nearby to walk for transport: 5,700 per km², unless the project sets another.",
            unit_label="% of people",
            grid_unit_label="meets the threshold (100) or not (0)",
        ),
        PopulationDensityThresholdParams,
    ),
    _threshold_flag(
        "local_nh_intersection_density",
        "intersection density",
        "connectivity",
        MetricLabel(
            label="Connected enough for walking",
            group=Group.STREETS,
            order=2,
            summary="Enough intersections nearby to walk for transport: 100 per km², unless the project sets another.",
            unit_label="% of people",
            grid_unit_label="meets the threshold (100) or not (0)",
        ),
        IntersectionDensityThresholdParams,
    ),
    _median_flag("above", ">", "greater", "higher", order=2),
    _median_flag("below", "<", "less", "lower", order=3),
)


def _build_reference_flag(flag: ReferenceFlag) -> tuple[dict[str, Any], KernelBody]:
    def body(
        _ctx: IndicatorContext, inputs: dict[str, Any], params: Any
    ) -> IndicatorResultBatch:
        # Read at kernel time, so the flag follows the bundled reference file (a
        # scientific resource: its bytes are part of the flag's identity).
        reference = load_25city_reference()
        if flag.reference == "threshold":
            relationship = reference.thresholds[flag.base_slug].relationship
            criteria = float(params.threshold)
        else:
            relationship = cast(str, flag.relationship)
            criteria = reference.walkability_median
        return threshold_flag(
            inputs["value"], relationship=relationship, criteria=criteria
        )

    return dict(
        publication=flag.publication,
        # The walking thresholds are absolute tests, shown; the medians compare
        # with the 25 cities, hidden like ``all_cities_walkability``.
        default_display="hidden" if flag.reference == "median" else "shown",
        scientific_resources=_REFERENCE_RESOURCE,
        parameters=flag.parameters,
        slug=flag.slug,
        name=flag.name,
        description=flag.description,
        category=Topic.WALKABILITY,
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
                dependency_indicator_slug=flag.base_slug, projection="values"
            )
        },
    ), body


register_from_table(REFERENCE_FLAGS, _build_reference_flag, module=__name__)


def published_thresholds(sets: Mapping[str, Any]) -> dict[str, float]:
    """Per density with a walking threshold, the one its published share in ``sets``
    (current result sets by slug) was computed with; the reference's where a result
    is missing or older than the parameter."""
    reference = load_25city_reference().thresholds
    return {
        flag.base_slug: float(
            (sets[flag.slug].parameters_json if flag.slug in sets else {}).get(
                "threshold", reference[flag.base_slug].criteria
            )
        )
        for flag in REFERENCE_FLAGS
        if flag.reference == "threshold"
    }


__all__ = [
    "REFERENCE_FLAGS",
    "ReferenceFlag",
    "all_cities_walkability",
    "published_thresholds",
    "sp_access_pt_any_score",
    "sp_daily_living_score",
    "sp_walkability_index",
]
