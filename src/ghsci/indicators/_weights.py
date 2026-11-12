"""The effective population weight — one definition, two execution paths.

A regional indicator is a population-weighted mean over its grid cells. Population is
an **extensive** quantity, so a cell straddling the analysis-region boundary brings only
its *estimated* share of that population — the share the fraction allocates to the part
of the cell inside the region::

    effective_population_weight = population_total x analysis_region_overlap_fraction

    regional_indicator = SUM(value_i x w_i) / SUM(w_i)

**What this claims, and what it does not.** The fraction is the share of a cell's
*modelled* population that lies inside the region, measured on the source raster's own
pixels: it assumes population is uniform only within a source pixel (recorded in result
lineage as ``boundary_allocation_assumption``), not across the analysis cell, which at a
coarse grain or on a coastline puts people where the raster says there are none. It
**estimates** how much of the cell's population lies inside the region; it does **not**
locate residents, and the population surface it apportions is itself a model. Fractional
weighting is a standard, defensible estimator — strictly better founded than an
all-or-nothing threshold — but it is an estimate, and nothing here should be read as
asserting where people actually live.

The weight is *resolved*, never stored. A coverage-adjusted population observation
materialised at ingest would go stale the moment a scenario overrode
``population_total`` or swapped a cell, and would silently oblige scenario authors to
maintain a second derived row by hand.

Regional aggregation runs down two paths — a DuckDB pushdown on the baseline, and
Python under a scenario overlay — and they must agree to the last bit. This module is
the reference: the rules below are written once here, and the SQL mirrors them
explicitly. When they drift, the two paths disagree and nobody notices until a
scenario's city number quietly differs from its baseline.

The rules, in full:

- A child **participates** when it has a containment edge to the region *and* a
  non-null, finite indicator value. A child with a null or non-finite value is excluded
  from *both* the numerator and the denominator (it is not evidence of anything, so it
  should neither pull the mean nor pad it).
- A participating child with a **missing population** raises. Missing is not zero:
  a scenario meaning "nobody lives here" must override ``population_total`` to ``0``,
  not remove it. Dropping the cell instead would understate the city silently.
- A participating child with a missing, non-numeric, non-finite, negative or
  greater-than-one **multiplier** raises. A coverage fraction outside [0, 1] is a bug
  in grid construction, not a weight.
- Legacy GHSCI's mean (``regional_mean_missing_cells="count_weight"``) differs in the
  denominator: a child with a null or non-finite value is validated like a participant
  and its weight stays in ``Σw``, but it adds nothing to the numerator; a group with no
  valued child still yields no row. And with ``population_border_cells="whole"`` no
  multiplier is applied: a cell weighs all its people.
- A methodology can leave a border cell without a value: under ``grid_cell_min_inside`` a
  cell with too little of its area inside the region has no grid indicator at all
  (``_analysed_cells``), so it is a child without a value and does not participate.
- Non-participating cells are never inspected. A cell out in the acquisition buffer has
  no edge and no value; its data is nobody's business.
- A group whose effective denominator is zero yields no row.
"""

from __future__ import annotations

import math
from typing import Any

from ghsci.storage.errors import PreconditionFailedError

ANALYSIS_REGION_OVERLAP_ATTRIBUTE = "analysis_region_overlap_fraction"
"""The ``curated.feature.attributes_json`` key holding the share of a grid cell's
population that lies inside the unbuffered analysis region.

Stamped on every cell by ``RasterGridLoader``, measured on the source pixels as
P(cell ∩ region) ÷ P(cell) (``_grid_allocation.population_shares``), resampled cells
(``resample_m``) included, on the original raster's pixels; where a cell is one source
pixel, or holds no population, it is the cell's geodesic area fraction
(``analysis_region_area_fraction``, stamped alongside). Named here so the indicators that weight by it, the SQL that
multiplies by it, and the scenario service that derives it for an added cell all say the
same word."""

BOUNDARY_APPORTIONING_LINEAGE: dict[str, str] = {
    "population_boundary_method": "source_pixel_population_share",
    "boundary_allocation_assumption": (
        "uniform_population_distribution_within_source_pixel"
    ),
}
"""How a boundary cell's people were apportioned, recorded on every region-grain row
that weights by population. The assumption is named for what it is: population is taken
to be spread evenly within a SOURCE PIXEL, the finest support the data has. Under
``metric_regular`` the pixels have been redistributed into the fishnet before this
point, so the share is measured on the source again, at the grid build."""


def population_boundary_lineage(
    border_cells: str, *, missing_cells: str = "leave_out"
) -> dict[str, str]:
    """What a region-grain row's people counted of the cells the boundary cuts, and of
    the cells with no value (``population_border_cells``, ``regional_mean_missing_cells``
    of the methodology)."""
    lineage = (
        {
            "population_boundary_method": "whole_cells_touching_region",
            "boundary_allocation_assumption": "none_border_cells_counted_whole",
        }
        if border_cells == "whole"
        else dict(BOUNDARY_APPORTIONING_LINEAGE)
    )
    if missing_cells == "count_weight":
        lineage["cells_without_a_value"] = "people_kept_in_the_denominator"
    return lineage


def validated_population_weight(
    value: float | None, *, feature_id: Any, context: str
) -> float:
    """The population weight of a participating child, or raise."""
    if value is None:
        raise PreconditionFailedError(
            f"{context}: feature_id={feature_id!r} contributes an indicator value to "
            "the regional weighted mean but has no population observation. Missing "
            "population is not zero population — a cell nobody has measured cannot be "
            "silently dropped from the denominator, and a scenario that means 'nobody "
            "lives here' must override the observation to 0 rather than remove it."
        )
    weight = float(value)
    if not math.isfinite(weight):
        raise PreconditionFailedError(
            f"{context}: non-finite population weight {weight!r} for "
            f"feature_id={feature_id!r}."
        )
    if weight < 0.0:
        raise PreconditionFailedError(
            f"{context}: negative population weight {weight!r} for "
            f"feature_id={feature_id!r}."
        )
    return weight


def validated_multiplier(
    value: float | None, *, feature_id: Any, attribute_key: str, context: str
) -> float:
    """The coverage multiplier of a participating child, or raise."""
    if value is None:
        raise PreconditionFailedError(
            f"{context}: feature_id={feature_id!r} contributes to the regional "
            f"weighted mean but carries no usable {attribute_key!r} attribute (it is "
            "absent, or not a number). Its share of the analysis region is unknown, so "
            "its people cannot be apportioned; treating the absence as 1.0 would "
            "over-count a boundary cell and as 0.0 would erase it."
        )
    multiplier = float(value)
    if not math.isfinite(multiplier):
        raise PreconditionFailedError(
            f"{context}: non-finite {attribute_key} {multiplier!r} for "
            f"feature_id={feature_id!r}."
        )
    if multiplier < 0.0 or multiplier > 1.0:
        raise PreconditionFailedError(
            f"{context}: {attribute_key} {multiplier!r} for feature_id={feature_id!r} "
            "is outside [0, 1]. A cell cannot be less than none or more than all "
            "inside the region."
        )
    return multiplier


def effective_population_weight(
    population: float | None,
    multiplier: float | None,
    *,
    feature_id: Any,
    attribute_key: str = ANALYSIS_REGION_OVERLAP_ATTRIBUTE,
    context: str,
) -> float:
    """``population_total x analysis_region_overlap_fraction``, both validated.

    **Both factors are required.** There is deliberately no "``None`` means no
    multiplier" shortcut: a multiplier that was *declared* and resolved to ``None`` is
    a missing attribute, and letting it fall through as an implicit 1.0 would
    over-count exactly the boundary cells this whole mechanism exists to apportion. A
    caller that genuinely has no multiplier calls ``validated_population_weight``
    directly and says so.
    """
    return validated_population_weight(
        population, feature_id=feature_id, context=context
    ) * validated_multiplier(
        multiplier,
        feature_id=feature_id,
        attribute_key=attribute_key,
        context=context,
    )


__all__ = [
    "ANALYSIS_REGION_OVERLAP_ATTRIBUTE",
    "BOUNDARY_APPORTIONING_LINEAGE",
    "population_boundary_lineage",
    "effective_population_weight",
    "validated_multiplier",
    "validated_population_weight",
]
