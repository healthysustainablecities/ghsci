"""Family 4 ``__legacy`` — grid-cell aggregations of legacy
sample-point indicators (5).

Per ``docs/architecture/M10_LEGACY_PARITY_PLAN.md``: the legacy
aggregation kernel is identical in shape to the modern
``grouped_mean`` (per-grid-cell mean of sample-point upstream
values), but two things differ that warrant ``__legacy`` slugs:

1. **Upstream binding**: ``__legacy`` Family 4 reads from
   ``__legacy`` Family 1 (binary scores 0/1), whereas modern
   Family 4 reads from modern Family 1 (soft scores in [0,1]).

2. **Scaling for ``pct_access_*`` slugs**: the legacy v0
   ``calc_grid_pct_sp_indicators`` multiplies columns starting
   with ``pct_access`` by 100 to convert proportions to
   percentages (range 0–100). ``local_walkability__legacy`` is
   NOT multiplied (per legacy code) — z-score sum stays
   unbounded.

For the modern variants (no scaling, range [0,1]), see
``grid_aggregations.py``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._kernels import grouped_mean
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
)


def _legacy_pct_aggregation_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    """Per-grid-cell mean of sample-point binary scores, scaled to
    percentage (× 100). Legacy v0 ``calc_grid_pct_sp_indicators``
    behavior for ``pct_access_*`` columns."""
    for row in grouped_mean(inputs["sp_scores"]):
        # grouped_mean only emits IndicatorResultRows whose value is
        # numeric (sum/len), so the cast is safe; the IDL value-union
        # type forces the cast at the type-checker level.
        v = row.value
        if not isinstance(v, int | float):
            continue
        yield IndicatorResultRow(
            feature_id=row.feature_id,
            value=float(v) * 100.0,
        )


def _legacy_unscaled_aggregation_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    """Per-grid-cell mean, no scaling. Legacy v0 behavior for
    ``local_walkability`` (z-score sum stays unbounded)."""
    yield from grouped_mean(inputs["sp_scores"])


# (slug, name, upstream sample-point legacy slug, scale)
# scale: True → multiply by 100 (legacy pct_access_* convention)
_FAMILY_4_LEGACY: tuple[tuple[str, str, str, bool], ...] = (
    (
        "pct_access_500m_fresh_food_market_score__legacy",
        "Population-share with sample-point access to fresh food market (legacy %)",
        "sp_access_fresh_food_market_score__legacy",
        True,
    ),
    (
        "pct_access_500m_convenience_score__legacy",
        "Population-share with sample-point access to convenience store (legacy %)",
        "sp_access_convenience_score__legacy",
        True,
    ),
    (
        "pct_access_500m_pt_any_score__legacy",
        "Population-share with sample-point access to public transport (legacy %)",
        "sp_access_pt_any_score__legacy",
        True,
    ),
    (
        "pct_access_500m_public_open_space_any_score__legacy",
        "Population-share with sample-point access to public open space (legacy %)",
        "sp_access_public_open_space_any_score__legacy",
        True,
    ),
    (
        "local_walkability__legacy",
        "Grid-cell mean walkability index (legacy)",
        "sp_walkability_index__legacy",
        False,  # legacy does NOT × 100 walkability
    ),
)


def _build(row: tuple[str, str, str, bool]) -> tuple[dict[str, Any], KernelBody]:
    """The ``indicator(...)`` kwargs + the per-row kernel body for one Family-4
    ``__legacy`` entry. The body differs by ``scale_pct``: the ``pct_access_*``
    slugs scale ×100, ``local_walkability__legacy`` does not — so unlike the
    modern families this returns one of two kernels per row (the install +
    decoration are still handled by ``register_from_table``)."""
    slug, name, upstream_slug, scale_pct = row
    if scale_pct:
        unit = "percent_0_100"
        valid_max: float | None = 100.0
        body: KernelBody = _legacy_pct_aggregation_kernel
        scale_note = " Scaled to percentage (× 100)."
    else:
        unit = "z_score_sum"
        valid_max = None
        body = _legacy_unscaled_aggregation_kernel
        scale_note = " Unscaled (z-score sum, unbounded)."

    kwargs = dict(
        slug=slug,
        name=name,
        description=(
            f"Legacy v0 grid-cell aggregation: per-grid-cell mean of "
            f"upstream {upstream_slug!r} sample-point results.{scale_note}"
        ),
        category="aggregation",
        version="1-legacy",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit=unit,
        valid_min=0.0 if scale_pct else None,
        valid_max=valid_max,
        aggregation_method="weighted_mean",
        inputs={
            "sp_scores": IndicatorResultInput(
                dependency_indicator_slug=upstream_slug,
                grouped_by="grid_cell",
            ),
        },
    )
    return kwargs, body


_REGISTERED = register_from_table(_FAMILY_4_LEGACY, _build, module=__name__)

__all__ = ["_REGISTERED"]
