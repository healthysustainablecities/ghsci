"""Family 4 — grid-cell aggregations (5 indicators).

Per ``docs/architecture/11_INDICATOR_CATALOG.md`` Family 4 each
indicator reads ONE upstream sample-point ``IndicatorResult``
stream with ``grouped_by="grid_cell"`` and emits a per-grid-cell
mean.

The worker resolves the grouping (direct parent relationship,
depth=1: ``sample_point.parent_type_slug='grid_cell'``) and hands
the kernel ``dict[grid_cell_id, list[IndicatorResultRow]]``.
The kernel just calls ``grouped_mean``.

Adding a new grid-cell aggregation = one manifest tuple row.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
)


def _grid_mean_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    """Shared kernel for every Family-4 indicator: per-group mean
    of the sample-point upstream's values.

    The worker delivers ``inputs['sp_scores']`` already aggregated as
    ``dict[parent_feature_id, mean_value]`` via the SQL-pushdown path
    declared by ``IndicatorResultInput(aggregation='mean')`` below.
    The kernel just emits one row per (parent, value)."""
    for parent_id, mean_value in inputs["sp_scores"].items():
        yield IndicatorResultRow(feature_id=parent_id, value=float(mean_value))


# (slug, name, upstream_indicator_slug)
_FAMILY_4: tuple[tuple[str, str, str], ...] = (
    (
        "pct_access_500m_fresh_food_market_score",
        "Population-share with sample-point access to fresh food market",
        "sp_access_fresh_food_market_score",
    ),
    (
        "pct_access_500m_convenience_score",
        "Population-share with sample-point access to convenience store",
        "sp_access_convenience_score",
    ),
    (
        "pct_access_500m_pt_any_score",
        "Population-share with sample-point access to public transport",
        "sp_access_pt_any_score",
    ),
    (
        "pct_access_500m_public_open_space_any_score",
        "Population-share with sample-point access to public open space",
        "sp_access_public_open_space_any_score",
    ),
    (
        "local_walkability",
        "Grid-cell mean walkability index",
        "sp_walkability_index",
    ),
)


def _make(slug: str, name: str, upstream_slug: str) -> Any:
    """Bind a grid-cell aggregator at module scope BEFORE
    decoration so spec.implementation_ref resolves to an importable
    callable (per the M10.4c round-1 codex finding)."""

    def _kernel(
        ctx: IndicatorContext,
        inputs: dict[str, Any],
        params: Any,
    ) -> Iterable[IndicatorResultRow]:
        return _grid_mean_kernel(ctx, inputs, params)

    _kernel.__module__ = __name__
    _kernel.__name__ = slug
    _kernel.__qualname__ = slug
    globals()[slug] = _kernel

    return indicator(
        slug=slug,
        name=name,
        description=(
            f"Mean of upstream {upstream_slug!r} sample-point results, "
            "grouped to grid_cell via direct parent containment."
        ),
        category="aggregation",
        version="1",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="score_0_1" if "score" in slug else "index",
        valid_min=0.0,
        # Family 4 indicators that aggregate scores stay in [0,1];
        # local_walkability inherits its range from the upstream
        # z-sum (unbounded), so leave valid_max unset.
        valid_max=1.0 if "score" in slug else None,
        aggregation_method="weighted_mean",
        inputs={
            "sp_scores": IndicatorResultInput(
                dependency_indicator_slug=upstream_slug,
                grouped_by="grid_cell",
                aggregation="mean",
            ),
        },
    )(_kernel)


_REGISTERED = tuple(_make(*entry) for entry in _FAMILY_4)

__all__ = ["_REGISTERED"]
