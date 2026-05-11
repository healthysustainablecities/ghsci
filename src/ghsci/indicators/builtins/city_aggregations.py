"""Family 5 — city-grain population-weighted aggregations (5 indicators).

Per ``docs/architecture/11_INDICATOR_CATALOG.md`` Family 5 each
indicator reads TWO ``grouped_by="region"`` inputs:

1. ``cell_value`` — the upstream Family-4 (or Family-2-gc) grid-cell
   indicator's results, grouped to region.
2. ``cell_population`` — the per-grid_cell ``population_total``
   observation, grouped to region. This is the same observation
   key ``RasterGridLoader.produces_observation_keys`` declares.

The worker resolves each grouping independently (direct parent
relationship, depth=1: ``grid_cell.parent_type_slug='region'``);
the kernel zips the two ``dict[region_id, list[Row]]`` shapes by
``feature_id`` (grid_cell id) and emits the population-weighted
mean per region.

**Population year.** Year provenance lives on the data_source row
(``data_source.upstream_version`` carries the GHS-POP year per
``RasterGridLoader``'s ``upstream_version`` parameter). The
attribute_key stays year-agnostic so the catalog declaration
matches the loader's static contract; multi-year scenarios
materialize as multiple data_source rows with distinct
upstream_versions, all writing under the same attribute key with
the appropriate ingestion_run_id lineage.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
    ObservationInput,
)


def _city_weighted_mean_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    """Shared kernel for every Family-5 indicator: the worker
    delivers ``inputs['cell_value']`` already population-weighted-
    aggregated as ``dict[region_id, mean_value]`` via the
    SQL-pushdown path declared by
    ``IndicatorResultInput(aggregation='weighted_mean',
    weight_input='cell_population')``. The kernel emits one row
    per (region, value)."""
    for region_id, weighted_mean in inputs["cell_value"].items():
        yield IndicatorResultRow(feature_id=region_id, value=float(weighted_mean))


# Catalog v1 weights by ``population_total`` — the year-agnostic
# observation key that ``RasterGridLoader.produces_observation_keys``
# declares. Year provenance lives on ``data_source.upstream_version``;
# see module docstring.
_POPULATION_WEIGHT_ATTRIBUTE_KEY = "population_total"


# (slug, name, upstream_indicator_slug, value_unit)
_FAMILY_5: tuple[tuple[str, str, str, str], ...] = (
    (
        "pop_pct_access_500m_fresh_food_market_score",
        "Population-weighted regional access to fresh food market",
        "pct_access_500m_fresh_food_market_score",
        "score_0_1",
    ),
    (
        "pop_pct_access_500m_pt_any_score",
        "Population-weighted regional access to public transport",
        "pct_access_500m_pt_any_score",
        "score_0_1",
    ),
    (
        "pop_nh_pop_density",
        "Population-weighted regional neighbourhood population density",
        "local_nh_population_density",
        "people_per_km2",
    ),
    (
        "pop_nh_intersection_density",
        "Population-weighted regional neighbourhood intersection density",
        "local_nh_intersection_density",
        "intersections_per_km2",
    ),
    (
        "pop_walkability",
        "Population-weighted regional walkability",
        "local_walkability",
        "index",
    ),
)


def _make(slug: str, name: str, upstream_slug: str, value_unit: str) -> Any:
    """Bind a city-grain aggregator at module scope BEFORE
    decoration so spec.implementation_ref resolves to an importable
    callable (per the M10.4c round-1 codex finding)."""

    def _kernel(
        ctx: IndicatorContext,
        inputs: dict[str, Any],
        params: Any,
    ) -> Iterable[IndicatorResultRow]:
        return _city_weighted_mean_kernel(ctx, inputs, params)

    _kernel.__module__ = __name__
    _kernel.__name__ = slug
    _kernel.__qualname__ = slug
    globals()[slug] = _kernel

    return indicator(
        slug=slug,
        name=name,
        description=(
            f"Per-region population-weighted mean of upstream "
            f"{upstream_slug!r}, weighted by grid-cell "
            f"{_POPULATION_WEIGHT_ATTRIBUTE_KEY!r} observations."
        ),
        category="aggregation",
        version="1",
        computation_kind="composite",
        result_grain="region",
        value_type="numeric",
        unit=value_unit,
        valid_min=0.0 if value_unit != "index" else None,
        valid_max=1.0 if value_unit == "score_0_1" else None,
        # Already aggregated to region; report the source method
        # ("weighted_mean") for consistency. The catalog enum doesn't
        # include a "none" sentinel.
        aggregation_method="weighted_mean",
        inputs={
            "cell_value": IndicatorResultInput(
                dependency_indicator_slug=upstream_slug,
                grouped_by="region",
                aggregation="weighted_mean",
                weight_input="cell_population",
            ),
            "cell_population": ObservationInput(
                attribute_key=_POPULATION_WEIGHT_ATTRIBUTE_KEY,
                feature_type_slug="grid_cell",
                grouped_by="region",
            ),
        },
    )(_kernel)


_REGISTERED = tuple(_make(*entry) for entry in _FAMILY_5)

__all__ = ["_REGISTERED"]
