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
changes only the *grain*, never the quantity.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from ghsci.indicators._weights import ANALYSIS_REGION_OVERLAP_ATTRIBUTE
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._kernels import aggregated_mean_passthrough
from ghsci.indicators.builtins._params import AggregationOutputParams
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
# brings only its share: ``population_total × analysis_region_overlap_fraction``.
#
# The two factors are multiplied at compute time, never stored pre-multiplied. A
# coverage-adjusted population observation would go stale the moment a scenario
# overrode ``population_total`` or swapped a cell.
_POPULATION_WEIGHT_ATTRIBUTE_KEY = "population_total"
_COVERAGE_MULTIPLIER_ATTRIBUTE_KEY = ANALYSIS_REGION_OVERLAP_ATTRIBUTE

_BOUNDARY_LINEAGE = {
    "population_boundary_method": "geodesic_fractional_cell_coverage",
    "boundary_allocation_assumption": (
        "uniform_population_distribution_within_analysis_grid_cell"
    ),
}
"""How a boundary cell's people were apportioned, recorded on every region-grain row.

The assumption is named for what it actually is: population is taken to be spread
evenly *within an analysis grid cell*. Not "within the source cell" — under
``metric_regular`` the raster's pixels have already been redistributed into the
analysis grid before this point, so the source pixel is no longer the unit being
assumed uniform."""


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
    for region_id, weighted_mean in inputs["cell_value"].items():
        yield IndicatorResultRow(
            feature_id=region_id,
            value=float(weighted_mean),
            lineage_json=dict(_BOUNDARY_LINEAGE),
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
    category: str = "aggregation"
    valid_min: float | None = 0.0
    valid_max: float | None = None
    scale_percent: bool = False
    """grid access scores only: carry ``AggregationOutputParams`` so the passthrough
    kernel scales the mean ×100 to the published [0, 100] percentage."""
    grid_alias: str = "sp_scores"
    """input alias for a ``grid_cell`` rollup (``sp_density`` for the density
    producers, matching the former Family 2-gc table). Unused for region rollups."""


def _build(r: Rollup) -> tuple[dict[str, Any], KernelBody]:
    common: dict[str, Any] = dict(
        slug=r.slug,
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
        if r.scale_percent:
            kwargs["parameters"] = AggregationOutputParams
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


# (base_slug, grid slug + name, region slug + name) for the 9 access chains — the
# only chains that scale to percent at grid level. Region inherits the percentage.
_ACCESS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "fresh_food_market",
        "pct_access_500m_fresh_food_market_score",
        "Population-share with sample-point access to fresh food market",
        "pop_pct_access_500m_fresh_food_market_score",
        "Population-weighted regional access to fresh food market",
    ),
    (
        "convenience",
        "pct_access_500m_convenience_score",
        "Population-share with sample-point access to convenience store",
        "pop_pct_access_500m_convenience_score",
        "Population-weighted regional access to convenience store",
    ),
    (
        "pt_osm_any",
        "pct_access_500m_pt_osm_any_score",
        "Population-share with sample-point access to public transport (OSM)",
        "pop_pct_access_500m_pt_osm_any_score",
        "Population-weighted regional access to public transport (OSM)",
    ),
    (
        "public_open_space_any",
        "pct_access_500m_public_open_space_any_score",
        "Population-share with sample-point access to public open space",
        "pop_pct_access_500m_public_open_space_any_score",
        "Population-weighted regional access to public open space",
    ),
    (
        "public_open_space_large",
        "pct_access_500m_public_open_space_large_score",
        "Population-share with sample-point access to large public open space",
        "pop_pct_access_500m_public_open_space_large_score",
        "Population-weighted regional access to large public open space",
    ),
    (
        "pt_gtfs_any",
        "pct_access_500m_pt_gtfs_any_score",
        "Population-share with sample-point access to public transport (GTFS)",
        "pop_pct_access_500m_pt_gtfs_any_score",
        "Population-weighted regional access to public transport (GTFS)",
    ),
    (
        "pt_gtfs_freq_30",
        "pct_access_500m_pt_gtfs_freq_30_score",
        "Population-share with sample-point access to PT (GTFS, headway <=30min)",
        "pop_pct_access_500m_pt_gtfs_freq_30_score",
        "Population-weighted regional access to PT (GTFS, headway <=30min)",
    ),
    (
        "pt_gtfs_freq_20",
        "pct_access_500m_pt_gtfs_freq_20_score",
        "Population-share with sample-point access to PT (GTFS, headway <=20min)",
        "pop_pct_access_500m_pt_gtfs_freq_20_score",
        "Population-weighted regional access to PT (GTFS, headway <=20min)",
    ),
    (
        "pt_any",
        "pct_access_500m_pt_any_score",
        "Population-share with sample-point access to public transport",
        "pop_pct_access_500m_pt_any_score",
        "Population-weighted regional access to public transport",
    ),
)


def _access_rollups() -> list[Rollup]:
    out: list[Rollup] = []
    for key, grid_slug, grid_name, region_slug, region_name in _ACCESS:
        base = f"sp_access_{key}_score"
        out.append(
            Rollup(
                base_slug=base,
                to_grain="grid_cell",
                slug=grid_slug,
                name=grid_name,
                unit="percent_0_100",
                valid_max=100.0,
                scale_percent=True,
            )
        )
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
)

ROLLUPS: tuple[Rollup, ...] = (*_access_rollups(), *_OTHER)

_REGISTERED = register_from_table(ROLLUPS, _build, module=__name__)

__all__ = ["ROLLUPS", "Rollup"]
