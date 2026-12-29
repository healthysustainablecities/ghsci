"""Rollup indicators — a coarser-grain indicator is the finer grain *aggregated up*.

A rollup IS a derived indicator. The worker already executes the aggregation
declaratively (``IndicatorResultInput(grouped_by=…, aggregation=…)``; the
kernels are passthroughs), so each coarser-grain slug is *generated*
from one ``Rollup`` row instead of being hand-authored. This collapses the former
three parallel rollup tables — Family 2-gc (``density.py``), Family 4
(``grid_aggregations.py``), Family 5 (``city_aggregations.py``) — into one
declaration table. See ``docs/architecture/11_INDICATOR_CATALOG.md``.

Each chain (a sample_point base indicator) rolls up to a ``grid_cell`` mean and a
``region`` population-weighted mean. Sample-point bases (access scores, composites,
density producers) and the city profile (area, population, counts and their
ratios, ``city_profile.py``) stay authored in their own modules — a rollup
changes only the *grain*, never the quantity (a region rollup with ``weighting="none"``
is the plain mean of the grid cells, a different quantity from the population-weighted
one, and so a metric family of its own).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from ghsci.indicators._metric_labels import Group, MetricLabel, Topic
from ghsci.indicators._weights import (
    ANALYSIS_REGION_OVERLAP_ATTRIBUTE,
    population_boundary_lineage,
)
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._kernels import aggregated_mean_passthrough
from ghsci.indicators.builtins.composites import REFERENCE_FLAGS
from ghsci.indicators.builtins.destinations import (
    ROUTED,
    access_share_slug,
    grid_access_slug,
)
from ghsci.indicators.builtins.urban_heat import (
    GUHVI_SLUG,
    HEAT_INPUTS,
    HEAT_SUB_INDICES,
    MEASURED_SLUG,
    MOST_VULNERABLE_SLUG,
)
from ghsci.indicators.idl import (
    FeatureAttributeInput,
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
    ObservationInput,
)

# Region aggregations are weighted by each cell's population — but by the population
# that is actually *in the region*, not the population of the whole cell. A grid cell
# straddling the boundary is only partly inside, and population is extensive, so it
# brings only its share: ``population_total × analysis_region_overlap_fraction``, the
# fraction being the share of its people the source pixels put inside the region.
#
# The two factors are multiplied at compute time, never stored pre-multiplied. A
# coverage-adjusted population would go stale the moment a scenario
# overrode ``population_total`` or swapped a cell.
_POPULATION_WEIGHT_ATTRIBUTE_KEY = "population_total"
_COVERAGE_MULTIPLIER_ATTRIBUTE_KEY = ANALYSIS_REGION_OVERLAP_ATTRIBUTE


def _city_weighted_mean_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    """Region rollup kernel: the worker delivers ``inputs['cell_value']`` already
    coverage-weighted-aggregated as ``dict[region_id, mean_value]``, via the
    ``IndicatorResultInput(aggregation='weighted_mean', weight_input='cell_population',
    weight_multiplier_input='cell_overlap')`` declaration below. Emit one row per
    (region, value), stamping how the boundary was handled."""
    lineage = population_boundary_lineage(
        ctx.methodology.population_border_cells,
        missing_cells=ctx.methodology.regional_mean_missing_cells,
    )
    for region_id, weighted_mean in inputs["cell_value"].items():
        yield IndicatorResultRow(
            feature_id=region_id,
            value=float(weighted_mean),
            lineage_json=dict(lineage),
        )


class Rollup(BaseModel):
    """One declared rollup derivation: ``base_slug`` aggregated up to ``to_grain``.

    ``grid_cell`` rollups are an arithmetic mean of the sample-point base;
    ``region`` rollups are a population-weighted mean of the grid base. Slugs,
    names, units and valid ranges are spelled out explicitly — published slugs are
    a parity contract, so nothing is derived by string convention."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    base_slug: str
    to_grain: Literal["grid_cell", "region"]
    slug: str
    name: str
    unit: str
    category: Topic
    """The rollup's topic: its base's (a coarser grain changes the grain, never the
    quantity, so never its topic)."""
    publication: MetricLabel | None = None
    valid_min: float | None = 0.0
    valid_max: float | None = None
    grid_alias: str = "sp_scores"
    """input alias for a ``grid_cell`` rollup (``sp_density`` for the density
    producers, matching the former Family 2-gc table). Unused for region rollups."""
    weighting: Literal["population", "none"] = "population"
    """How a ``region`` rollup combines its grid cells: ``population`` (the cell's
    people, the default) or ``none`` — every cell with a value counts once. Legacy
    GHSCI's city table holds both, the second under the grid's own names
    (``extra_unweighted_vars``). A ``none`` rollup is its own metric family
    (``metric_family`` = its slug): it is a different quantity from the weighted one."""


def _build(r: Rollup) -> tuple[dict[str, Any], KernelBody]:
    common: dict[str, Any] = dict(
        slug=r.slug,
        publication=r.publication,
        name=r.name,
        category=r.category,
        version="1",
        computation_kind="composite",
        result_grain=r.to_grain,
        value_type="numeric",
        unit=r.unit,
        valid_min=r.valid_min,
        valid_max=r.valid_max,
        aggregation_method="weighted_mean",
    )
    if r.to_grain == "grid_cell":
        description = (
            f"Mean of upstream {r.base_slug!r} sample-point results, "
            "grouped to grid_cell via direct parent containment."
        )
        kwargs = dict(
            **common,
            description=description,
            inputs={
                r.grid_alias: IndicatorResultInput(
                    dependency_indicator_slug=r.base_slug,
                    grouped_by="grid_cell",
                    aggregation="mean",
                ),
            },
        )
        return kwargs, aggregated_mean_passthrough

    if r.weighting == "none":
        # region: plain mean of the grid cells that have a value (legacy
        # ``gdf_grid[extra_unweighted_vars].mean()``, pandas skipping NaN).
        kwargs = dict(
            **{**common, "aggregation_method": "mean"},
            description=(
                f"Per-region mean of upstream {r.base_slug!r} over the grid cells that "
                "have a value, each cell counted once whatever its population — the "
                "unweighted twin of the population-weighted regional figure."
            ),
            metric_family=r.slug,
            output_of=r.base_slug,
            inputs={
                "cell_value": IndicatorResultInput(
                    dependency_indicator_slug=r.base_slug,
                    grouped_by="region",
                    aggregation="mean",
                ),
            },
        )
        return kwargs, aggregated_mean_passthrough

    # region: coverage-weighted-population mean of the grid base.
    kwargs = dict(
        **common,
        description=(
            f"Per-region population-weighted mean of upstream {r.base_slug!r}, "
            f"weighted by each grid cell's {_POPULATION_WEIGHT_ATTRIBUTE_KEY!r} times "
            f"its {_COVERAGE_MULTIPLIER_ATTRIBUTE_KEY!r} — so a cell straddling the "
            "analysis-region boundary contributes its people in proportion to how "
            "much of it lies inside."
        ),
        inputs={
            "cell_value": IndicatorResultInput(
                dependency_indicator_slug=r.base_slug,
                grouped_by="region",
                aggregation="weighted_mean",
                weight_input="cell_population",
                weight_multiplier_input="cell_overlap",
            ),
            "cell_population": ObservationInput(
                attribute_key=_POPULATION_WEIGHT_ATTRIBUTE_KEY,
                feature_type_slug="grid_cell",
                grouped_by="region",
            ),
            "cell_overlap": FeatureAttributeInput(
                feature_type_slug="grid_cell",
                attribute_key=_COVERAGE_MULTIPLIER_ATTRIBUTE_KEY,
            ),
        },
    )
    return kwargs, _city_weighted_mean_kernel


def _access_rollups() -> list[Rollup]:
    """Regional population-weighted summaries of direct grid accessibility, one per
    routed destination of the registry and one for ``pt_any`` (the better of the
    GTFS and OpenStreetMap stops).

    Grid accessibility is no longer a mean over persisted street samples. Its
    complete grid result is authored by ``grid_accessibility``; only the
    scientifically separate population-weighted regional view is a rollup.
    """
    phrases = [(d.key, d.access.phrase) for d in ROUTED]
    return [
        Rollup(
            base_slug=grid_access_slug(key),
            to_grain="region",
            slug=access_share_slug(key),
            category=Topic.ACCESS,
            name=f"Population-weighted regional access to {phrase}",
            unit="percent_0_100",
            valid_max=100.0,
        )
        for key, phrase in [*phrases, ("pt_any", "public transport (any source)")]
    ]


# Non-access chains: composites (daily_living, walkability) + the two neighbourhood
# densities. Grid densities keep the alias "sp_density"; every rollup names its
# base's topic. index metrics have no valid_max, and
# region index metrics have no valid_min either (matching the former tables).
_OTHER: tuple[Rollup, ...] = (
    Rollup(
        base_slug="sp_daily_living_score",
        to_grain="grid_cell",
        slug="local_daily_living",
        category=Topic.WALKABILITY,
        name="Grid-cell mean daily living score",
        unit="index",
    ),
    Rollup(
        base_slug="local_daily_living",
        to_grain="region",
        slug="pop_daily_living",
        category=Topic.WALKABILITY,
        name="Population-weighted regional daily living score",
        unit="index",
        valid_min=None,
    ),
    Rollup(
        publication=MetricLabel(
            label="All daily needs nearby",
            order=2,
            summary=(
                "A food market, a convenience store and a public transport stop, "
                "each within a 500 m walk."
            ),
            unit_label="% with all three",
            grid_unit_label="Street points with all three (%)",
        ),
        base_slug="sp_all_daily_needs",
        to_grain="grid_cell",
        slug="pct_all_daily_needs",
        category=Topic.WALKABILITY,
        name="Grid-cell share with all daily needs",
        unit="score_0_100",
        valid_max=100.0,
    ),
    Rollup(
        base_slug="pct_all_daily_needs",
        to_grain="region",
        slug="pop_pct_all_daily_needs",
        category=Topic.WALKABILITY,
        name="Population share with all daily needs",
        unit="percent_0_100",
        valid_max=100.0,
    ),
    Rollup(
        base_slug="sp_walkability_index",
        to_grain="grid_cell",
        slug="local_walkability",
        category=Topic.WALKABILITY,
        name="Grid-cell mean walkability index",
        unit="index",
        # A mean of z-scores is negative for anywhere below the city mean, so it
        # has no lower bound. This inherited the ``valid_min=0.0`` default while
        # its own input (``sp_walkability_index``, "z-score sum", unbounded) and
        # its own region-grain rollup (``pop_walkability``, valid_min=None) both
        # declare none. Real Monaco grid cells reach -10.6.
        valid_min=None,
    ),
    Rollup(
        base_slug="local_walkability",
        to_grain="region",
        slug="pop_walkability",
        category=Topic.WALKABILITY,
        name="Population-weighted regional walkability",
        unit="index",
        valid_min=None,
    ),
    Rollup(
        publication=MetricLabel(
            label="Neighbourhood population density",
            group=Group.DENSITY,
            order=1,
            summary="People per km² in the surrounding walkable neighbourhood.",
            unit_label="people per km²",
        ),
        base_slug="sp_local_nh_avg_pop_density",
        to_grain="grid_cell",
        slug="local_nh_population_density",
        category=Topic.WALKABILITY,
        name="Grid-cell mean local-neighbourhood population density",
        unit="people_per_km2",
        grid_alias="sp_density",
    ),
    Rollup(
        base_slug="local_nh_population_density",
        to_grain="region",
        slug="pop_nh_pop_density",
        category=Topic.WALKABILITY,
        name="Population-weighted regional neighbourhood population density",
        unit="people_per_km2",
    ),
    Rollup(
        publication=MetricLabel(
            label="Neighbourhood street connectivity",
            group=Group.STREETS,
            order=1,
            summary="Street intersections per km² in the surrounding walkable neighbourhood.",
            unit_label="intersections per km²",
        ),
        base_slug="sp_local_nh_avg_intersection_density",
        to_grain="grid_cell",
        slug="local_nh_intersection_density",
        category=Topic.WALKABILITY,
        name="Grid-cell mean local-neighbourhood intersection density",
        unit="intersections_per_km2",
        grid_alias="sp_density",
    ),
    Rollup(
        base_slug="local_nh_intersection_density",
        to_grain="region",
        slug="pop_nh_intersection_density",
        category=Topic.WALKABILITY,
        name="Population-weighted regional neighbourhood intersection density",
        unit="intersections_per_km2",
    ),
    # Legacy GHSCI's city table also holds the plain (unweighted) mean of the four
    # ``local_*`` grid columns (``extra_unweighted_vars``), under the grid's names.
    # ghsci slugs are unique across grains, so they are named like the weighted
    # figures (``pop_*``) with ``mean_`` for ``pop_``.
    Rollup(
        base_slug="local_nh_population_density",
        to_grain="region",
        slug="mean_nh_pop_density",
        category=Topic.WALKABILITY,
        name="Regional mean neighbourhood population density",
        unit="people_per_km2",
        weighting="none",
    ),
    Rollup(
        base_slug="local_nh_intersection_density",
        to_grain="region",
        slug="mean_nh_intersection_density",
        category=Topic.WALKABILITY,
        name="Regional mean neighbourhood intersection density",
        unit="intersections_per_km2",
        weighting="none",
    ),
    Rollup(
        base_slug="local_daily_living",
        to_grain="region",
        slug="mean_daily_living",
        category=Topic.WALKABILITY,
        name="Regional mean daily living score",
        unit="index",
        valid_min=None,
        weighting="none",
    ),
    Rollup(
        base_slug="local_walkability",
        to_grain="region",
        slug="mean_walkability",
        category=Topic.WALKABILITY,
        name="Regional mean walkability",
        unit="index",
        valid_min=None,
        weighting="none",
    ),
)


def _reference_shares() -> list[Rollup]:
    """Legacy GHSCI's report shares: the population living in neighbourhoods that meet
    the 25-city walking thresholds, or whose walkability is above or below the 25-city
    median, one per flag of ``composites.REFERENCE_FLAGS`` (the flags are 100 or 0)."""
    return [
        Rollup(
            base_slug=flag.slug,
            to_grain="region",
            slug=flag.share_slug,
            category=Topic.WALKABILITY,
            name=flag.share_name,
            unit="percent_0_100",
            valid_max=100.0,
        )
        for flag in REFERENCE_FLAGS
    ]


def _heat_rollups() -> list[Rollup]:
    """The people's view of the heat index: land surface temperature, the one input
    published (here, its grid step being an intermediate), the sub-indices and the
    index, the share of people in its most vulnerable class and the share who have an
    index at all, as population-weighted means."""
    [lst] = HEAT_INPUTS
    inputs = [
        Rollup(
            base_slug=lst.slug,
            to_grain="region",
            slug=f"pop_{lst.slug}",
            category=Topic.URBAN_HEAT,
            name=f"Population-weighted {lst.name.removeprefix('Grid cell ')}",
            publication=MetricLabel(
                label="Land surface temperature",
                order=1,
                summary="How hot the ground gets in the hottest four months.",
                unit_label="°C",
            ),
            unit=lst.unit,
            valid_min=lst.valid_min,
            valid_max=lst.valid_max,
        )
    ]
    scores = [
        Rollup(
            base_slug=slug,
            to_grain="region",
            slug=f"pop_{slug}",
            category=Topic.URBAN_HEAT,
            name=name,
            unit=unit,
            valid_max=100.0,
        )
        for slug, name, unit in (
            *(
                (
                    index.slug,
                    f"Population-weighted {index.name.removeprefix('Grid cell ')}",
                    "score_0_100",
                )
                for index in HEAT_SUB_INDICES
            ),
            (
                GUHVI_SLUG,
                "Population-weighted urban heat vulnerability index",
                "score_0_100",
            ),
            (
                MOST_VULNERABLE_SLUG,
                "Share of people in the most vulnerable class of urban heat",
                "percent_0_100",
            ),
            (MEASURED_SLUG, "Share of people with a heat index", "percent_0_100"),
        )
    ]
    return [*inputs, *scores]


ROLLUPS: tuple[Rollup, ...] = (
    *_access_rollups(),
    *_OTHER,
    *_reference_shares(),
    *_heat_rollups(),
)

_REGISTERED = register_from_table(ROLLUPS, _build, module=__name__)

__all__ = ["ROLLUPS", "Rollup"]
