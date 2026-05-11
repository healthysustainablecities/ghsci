"""Family 5 ``__legacy`` — city-grain aggregations of legacy
grid-cell indicators (3).

Per the M10.6 audit (``M10_LEGACY_PARITY_PLAN.md``), Family 5
needs ``__legacy`` variants ONLY for the indicators whose chain
contains a divergent upstream:

- 5.1 ``pop_pct_access_500m_fresh_food_market_score__legacy``
- 5.2 ``pop_pct_access_500m_pt_any_score__legacy``
- 5.5 ``pop_walkability__legacy``

Family 5.3 (``pop_nh_pop_density``) and 5.4
(``pop_nh_intersection_density``) DO NOT need ``__legacy``
variants because their upstream chain (Family 2 + Family 2-gc)
has no algorithmic divergence — the same modern slugs match
legacy values.

The kernel is identical to the modern Family 5
(``grouped_population_weighted_mean``) — only the upstream slug
binding differs. v2's algorithm matches legacy exactly:
``Σ(pop · v) / Σ pop``.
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


def _legacy_city_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    """Same kernel as modern Family 5; only upstream binding
    differs. Legacy + modern share ``Σ(pop · v) / Σ pop``. After
    Slice 3 the worker delivers ``cell_value`` pre-aggregated as
    ``dict[region, float]`` via the SQL-pushdown path."""
    for region_id, weighted_mean in inputs["cell_value"].items():
        yield IndicatorResultRow(feature_id=region_id, value=float(weighted_mean))


_POPULATION_WEIGHT_ATTRIBUTE_KEY = "population_total"


# (slug, name, upstream Family-4 legacy slug, value_unit)
_FAMILY_5_LEGACY: tuple[tuple[str, str, str, str], ...] = (
    (
        "pop_pct_access_500m_fresh_food_market_score__legacy",
        "Population-weighted regional access to fresh food market (legacy %)",
        "pct_access_500m_fresh_food_market_score__legacy",
        "percent_0_100",
    ),
    (
        "pop_pct_access_500m_pt_any_score__legacy",
        "Population-weighted regional access to public transport (legacy %)",
        "pct_access_500m_pt_any_score__legacy",
        "percent_0_100",
    ),
    (
        "pop_walkability__legacy",
        "Population-weighted regional walkability (legacy)",
        "local_walkability__legacy",
        "z_score_sum",
    ),
)


def _make_legacy(slug: str, name: str, upstream_slug: str, value_unit: str) -> Any:
    def _kernel(
        ctx: IndicatorContext,
        inputs: dict[str, Any],
        params: Any,
    ) -> Iterable[IndicatorResultRow]:
        return _legacy_city_kernel(ctx, inputs, params)

    _kernel.__module__ = __name__
    _kernel.__name__ = slug
    _kernel.__qualname__ = slug
    globals()[slug] = _kernel

    return indicator(
        slug=slug,
        name=name,
        description=(
            f"Legacy v0 city-grain aggregation: per-region "
            f"population-weighted mean of upstream {upstream_slug!r}, "
            f"weighted by grid-cell {_POPULATION_WEIGHT_ATTRIBUTE_KEY!r} "
            "observations. Reproduces "
            "_12_aggregation.calc_cities_pop_pct_indicators."
        ),
        category="aggregation",
        version="1-legacy",
        computation_kind="composite",
        result_grain="region",
        value_type="numeric",
        unit=value_unit,
        valid_min=0.0 if value_unit == "percent_0_100" else None,
        valid_max=100.0 if value_unit == "percent_0_100" else None,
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


_REGISTERED = tuple(_make_legacy(*entry) for entry in _FAMILY_5_LEGACY)

__all__ = ["_REGISTERED"]
