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

from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._params import AggregationOutputParams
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
    declared by ``IndicatorResultInput(aggregation='mean')`` below. The
    ``pct_access_*`` slugs carry ``AggregationOutputParams`` and scale the mean
    ×100 when ``output="percent"`` (legacy %); the density/walkability slugs have
    no params (``params is None`` → ``fraction``, no scaling)."""
    scale = 100.0 if getattr(params, "output", "fraction") == "percent" else 1.0
    for parent_id, mean_value in inputs["sp_scores"].items():
        yield IndicatorResultRow(feature_id=parent_id, value=float(mean_value) * scale)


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
        "pct_access_500m_pt_osm_any_score",
        "Population-share with sample-point access to public transport (OSM)",
        "sp_access_pt_osm_any_score",
    ),
    (
        "pct_access_500m_public_open_space_large_score",
        "Population-share with sample-point access to large public open space",
        "sp_access_public_open_space_large_score",
    ),
    (
        "pct_access_500m_pt_gtfs_any_score",
        "Population-share with sample-point access to public transport (GTFS)",
        "sp_access_pt_gtfs_any_score",
    ),
    (
        "pct_access_500m_pt_gtfs_freq_30_score",
        "Population-share with sample-point access to PT (GTFS, headway <=30min)",
        "sp_access_pt_gtfs_freq_30_score",
    ),
    (
        "pct_access_500m_pt_gtfs_freq_20_score",
        "Population-share with sample-point access to PT (GTFS, headway <=20min)",
        "sp_access_pt_gtfs_freq_20_score",
    ),
    (
        "local_daily_living",
        "Grid-cell mean daily living score",
        "sp_daily_living_score",
    ),
    (
        "local_walkability",
        "Grid-cell mean walkability index",
        "sp_walkability_index",
    ),
)


def _build(row: tuple[str, str, str]) -> tuple[dict[str, Any], KernelBody]:
    """The ``indicator(...)`` kwargs + shared kernel body for one Family-4 entry.
    The per-slug importable-attribute install (so spec.implementation_ref
    resolves to an importable callable) is handled by ``register_from_table``."""
    slug, name, upstream_slug = row
    kwargs: dict[str, Any] = dict(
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
        # The pct_access_* score aggregations are reported as a percentage
        # (published default AggregationOutputParams.output="percent" → ×100,
        # [0, 100]); local_walkability is an unbounded index.
        unit="percent_0_100" if "score" in slug else "index",
        valid_min=0.0,
        # Family 4 score aggregations land in [0, 100] (percent); local_walkability
        # inherits its range from the upstream z-sum (unbounded), so leave
        # valid_max unset.
        valid_max=100.0 if "score" in slug else None,
        aggregation_method="weighted_mean",
        inputs={
            "sp_scores": IndicatorResultInput(
                dependency_indicator_slug=upstream_slug,
                grouped_by="grid_cell",
                aggregation="mean",
            ),
        },
    )
    # Only the pct_access_* score aggregations carry the output-scaling param
    # (fraction vs percent). Density/walkability aggregations are unbounded
    # indices — never scaled — so they get no params model.
    if "score" in slug:
        kwargs["parameters"] = AggregationOutputParams
    return kwargs, _grid_mean_kernel


_REGISTERED = register_from_table(_FAMILY_4, _build, module=__name__)

__all__ = ["_REGISTERED"]
