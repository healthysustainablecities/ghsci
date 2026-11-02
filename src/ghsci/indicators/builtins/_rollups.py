"""Rollup indicators — a coarser-grain indicator is the finer grain *aggregated up*.

A rollup IS a derived indicator. The worker already executes the aggregation
declaratively (``IndicatorResultInput(grouped_by=…, aggregation=…)`` + SQL
pushdown; the kernels are passthroughs), so each coarser-grain slug is *generated*
from one ``Rollup`` row instead of being hand-authored. This collapses the former
three parallel rollup tables — Family 2-gc (``density.py``), Family 4
(``grid_aggregations.py``), Family 5 (``city_aggregations.py``) — into one
declaration table. See ``docs/architecture/11_INDICATOR_CATALOG.md``.

Each chain (a sample_point base indicator) rolls up to a ``grid_cell`` mean and a
``region`` population-weighted mean. Sample-point bases (access scores, composites,
density producers) and the non-rollup direct indicators (``population_per_sqkm``,
``pop_per_sqkm``, covariates) stay authored in their own modules — a rollup
changes only the *grain*, never the quantity (a region rollup with ``weighting="none"``
is the plain mean of the grid cells, a different quantity from the population-weighted
one, and so a metric family of its own).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from ghsci.indicators._metric_labels import MetricLabel
from ghsci.indicators._weights import (
    ANALYSIS_REGION_OVERLAP_ATTRIBUTE,
    population_boundary_lineage,
)
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._kernels import aggregated_mean_passthrough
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
# coverage-adjusted population observation would go stale the moment a scenario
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
    weight_multiplier_input='cell_overlap')`` declaration below — a SQL pushdown on the
    baseline, the same arithmetic in Python under a scenario. Emit one row per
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
    publication: MetricLabel | None = None
    category: str = "aggregation"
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
        if r.category == "density":
            description = (
                f"Grid-cell mean of upstream {r.base_slug!r} sample-point results, "
                "grouped via direct parent containment "
                "(sample_point.parent_type_slug='grid_cell')."
            )
        else:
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


# (key, grid slug, region slug + name) for the 9 access chains. The grid slugs
# are authored by ``grid_accessibility`` (this table only names the rollup
# BASE); the region rollup is the population-weighted percentage view.
_ACCESS: tuple[tuple[str, str, str, str], ...] = (
    (
        "fresh_food_market",
        "pct_access_500m_fresh_food_market_score",
        "pop_pct_access_500m_fresh_food_market_score",
        "Population-weighted regional access to fresh food market",
    ),
    (
        "convenience",
        "pct_access_500m_convenience_score",
        "pop_pct_access_500m_convenience_score",
        "Population-weighted regional access to convenience store",
    ),
    (
        "pt_osm_any",
        "pct_access_500m_pt_osm_any_score",
        "pop_pct_access_500m_pt_osm_any_score",
        "Population-weighted regional access to public transport (OSM)",
    ),
    (
        "public_open_space_any",
        "pct_access_500m_public_open_space_any_score",
        "pop_pct_access_500m_public_open_space_any_score",
        "Population-weighted regional access to public open space",
    ),
    (
        "public_open_space_large",
        "pct_access_500m_public_open_space_large_score",
        "pop_pct_access_500m_public_open_space_large_score",
        "Population-weighted regional access to large public open space",
    ),
    (
        "pt_gtfs_any",
        "pct_access_500m_pt_gtfs_any_score",
        "pop_pct_access_500m_pt_gtfs_any_score",
        "Population-weighted regional access to public transport (GTFS)",
    ),
    (
        "pt_gtfs_freq_30",
        "pct_access_500m_pt_gtfs_freq_30_score",
        "pop_pct_access_500m_pt_gtfs_freq_30_score",
        "Population-weighted regional access to PT (GTFS, headway <=30min)",
    ),
    (
        "pt_gtfs_freq_20",
        "pct_access_500m_pt_gtfs_freq_20_score",
        "pop_pct_access_500m_pt_gtfs_freq_20_score",
        "Population-weighted regional access to PT (GTFS, headway <=20min)",
    ),
    (
        "pt_any",
        "pct_access_500m_pt_any_score",
        "pop_pct_access_500m_pt_any_score",
        "Population-weighted regional access to public transport",
    ),
)


def _access_rollups() -> list[Rollup]:
    """Regional population-weighted summaries of direct grid accessibility.

    Grid accessibility is no longer a mean over persisted street samples. Its
    complete grid result is authored by ``grid_accessibility``; only the
    scientifically separate population-weighted regional view is a rollup.
    """
    out: list[Rollup] = []
    for _key, grid_slug, region_slug, region_name in _ACCESS:
        out.append(
            Rollup(
                base_slug=grid_slug,
                to_grain="region",
                slug=region_slug,
                name=region_name,
                unit="percent_0_100",
                valid_max=100.0,
            )
        )
    return out


# Non-access chains: composites (daily_living, walkability) + the two neighbourhood
# densities. Grid densities keep category="density" + alias "sp_density"; region
# rollups are all category="aggregation". index metrics have no valid_max, and
# region index metrics have no valid_min either (matching the former tables).
_OTHER: tuple[Rollup, ...] = (
    Rollup(
        base_slug="sp_daily_living_score",
        to_grain="grid_cell",
        slug="local_daily_living",
        name="Grid-cell mean daily living score",
        unit="index",
    ),
    Rollup(
        base_slug="local_daily_living",
        to_grain="region",
        slug="pop_daily_living",
        name="Population-weighted regional daily living score",
        unit="index",
        valid_min=None,
    ),
    Rollup(
        base_slug="sp_walkability_index",
        to_grain="grid_cell",
        slug="local_walkability",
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
        name="Population-weighted regional walkability",
        unit="index",
        valid_min=None,
    ),
    Rollup(
        publication=MetricLabel(
            label="Neighbourhood population density",
            summary="People per km² in the surrounding walkable neighbourhood.",
            unit_label="people per km²",
            topic="density",
        ),
        base_slug="sp_local_nh_avg_pop_density",
        to_grain="grid_cell",
        slug="local_nh_population_density",
        name="Grid-cell mean local-neighbourhood population density",
        unit="people_per_km2",
        category="density",
        grid_alias="sp_density",
    ),
    Rollup(
        base_slug="local_nh_population_density",
        to_grain="region",
        slug="pop_nh_pop_density",
        name="Population-weighted regional neighbourhood population density",
        unit="people_per_km2",
    ),
    Rollup(
        publication=MetricLabel(
            label="Neighbourhood street connectivity",
            summary="Street intersections per km² in the surrounding walkable neighbourhood.",
            unit_label="intersections per km²",
            topic="density",
        ),
        base_slug="sp_local_nh_avg_intersection_density",
        to_grain="grid_cell",
        slug="local_nh_intersection_density",
        name="Grid-cell mean local-neighbourhood intersection density",
        unit="intersections_per_km2",
        category="density",
        grid_alias="sp_density",
    ),
    Rollup(
        base_slug="local_nh_intersection_density",
        to_grain="region",
        slug="pop_nh_intersection_density",
        name="Population-weighted regional neighbourhood intersection density",
        unit="intersections_per_km2",
    ),
    # Legacy GHSCI's city table also holds the plain (unweighted) mean of the four
    # ``local_*`` grid columns (``extra_unweighted_vars``), under the grid's names.
    # ghsci slugs are unique across grains, so they are named like the weighted
    # figures (``pop_*``) with ``mean_`` for ``pop_``.
    Rollup(
        publication=MetricLabel(
            label="Neighbourhood population density, simple average",
            summary="The plain average over the city's map squares, whether or not anyone lives there.",
            unit_label="people per km²",
            topic="density",
        ),
        base_slug="local_nh_population_density",
        to_grain="region",
        slug="mean_nh_pop_density",
        name="Regional mean neighbourhood population density",
        unit="people_per_km2",
        weighting="none",
    ),
    Rollup(
        publication=MetricLabel(
            label="Neighbourhood street connectivity, simple average",
            summary="The plain average over the city's map squares, whether or not anyone lives there.",
            unit_label="intersections per km²",
            topic="density",
        ),
        base_slug="local_nh_intersection_density",
        to_grain="region",
        slug="mean_nh_intersection_density",
        name="Regional mean neighbourhood intersection density",
        unit="intersections_per_km2",
        weighting="none",
    ),
    Rollup(
        publication=MetricLabel(
            label="Daily living amenities nearby, simple average",
            summary="The plain average over the city's map squares, whether or not anyone lives there.",
            unit_label="amenities nearby (0 to 3)",
            topic="access",
        ),
        base_slug="local_daily_living",
        to_grain="region",
        slug="mean_daily_living",
        name="Regional mean daily living score",
        unit="index",
        valid_min=None,
        weighting="none",
    ),
    Rollup(
        publication=MetricLabel(
            label="Walkability, simple average",
            summary="The plain average over the city's map squares, whether or not anyone lives there.",
            unit_label="relative score",
            topic="walkability",
        ),
        base_slug="local_walkability",
        to_grain="region",
        slug="mean_walkability",
        name="Regional mean walkability",
        unit="index",
        valid_min=None,
        weighting="none",
    ),
    # Legacy GHSCI's report shares: the population living in neighbourhoods that
    # meet the 25-city walking thresholds, or whose walkability is above or below
    # the 25-city median (the grid flags are 100 or 0).
    Rollup(
        base_slug="local_nh_population_density_meets_threshold",
        to_grain="region",
        slug="pop_pct_nh_population_density_meets_threshold",
        name="Population share in neighbourhoods meeting the density threshold",
        unit="percent_0_100",
        valid_max=100.0,
    ),
    Rollup(
        base_slug="local_nh_intersection_density_meets_threshold",
        to_grain="region",
        slug="pop_pct_nh_intersection_density_meets_threshold",
        name="Population share in neighbourhoods meeting the connectivity threshold",
        unit="percent_0_100",
        valid_max=100.0,
    ),
    Rollup(
        base_slug="all_cities_walkability_above_median",
        to_grain="region",
        slug="pop_pct_all_cities_walkability_above_median",
        name="Population share with walkability above the 25-city median",
        unit="percent_0_100",
        valid_max=100.0,
    ),
    Rollup(
        base_slug="all_cities_walkability_below_median",
        to_grain="region",
        slug="pop_pct_all_cities_walkability_below_median",
        name="Population share with walkability below the 25-city median",
        unit="percent_0_100",
        valid_max=100.0,
    ),
)

ROLLUPS: tuple[Rollup, ...] = (*_access_rollups(), *_OTHER)

_REGISTERED = register_from_table(ROLLUPS, _build, module=__name__)

__all__ = ["ROLLUPS", "Rollup"]
