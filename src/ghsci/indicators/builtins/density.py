"""Family 2 + Family 2-gc — density pass-throughs (4 indicators).

Per ``docs/architecture/11_INDICATOR_CATALOG.md``:

- **Family 2** (sample_point grain, 2): pass through the
  pre-computed neighbourhood-density observations from
  ``AccessibilityLoader`` (population-within-1000m-network and
  intersection-density-within-1000m-network).
- **Family 2-gc** (grid_cell grain, 2): pass through the grid-cell
  population density and intersection density observations
  (``GhsPopLoader`` + ``AccessibilityLoader``-derived). These
  exist so Family 5.3 / 5.4 can read them via
  ``IndicatorResultInput`` and inherit the fingerprint reuse.

All four share Pattern B (``passthrough_obs``); they differ only
in ``slug`` / ``attribute_key`` / ``result_grain`` / ``unit``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ghsci.indicators.builtins._kernels import passthrough_obs
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultRow,
    ObservationInput,
)


def _passthrough_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    yield from passthrough_obs(inputs["obs"])


# (slug, name, attribute_key, feature_type_slug, result_grain, unit)
_DENSITIES: tuple[tuple[str, str, str, str, str, str], ...] = (
    # Family 2 — sample-point neighbourhood densities.
    (
        "sp_local_nh_avg_pop_density",
        "Sample-point local neighbourhood average population density",
        "population_within_1000m_network_per_sqkm",
        "sample_point",
        "sample_point",
        "people_per_km2",
    ),
    (
        "sp_local_nh_avg_intersection_density",
        "Sample-point local neighbourhood average intersection density",
        "intersection_density_within_1000m_network_per_sqkm",
        "sample_point",
        "sample_point",
        "intersections_per_km2",
    ),
    # Family 2-gc — grid-cell direct density indicators (read by
    # Family 5.3 / 5.4 through IndicatorResultInput).
    (
        "local_nh_population_density",
        "Grid-cell local neighbourhood population density",
        "population_per_sqkm",
        "grid_cell",
        "grid_cell",
        "people_per_km2",
    ),
    (
        "local_nh_intersection_density",
        "Grid-cell local neighbourhood intersection density",
        "intersection_density_per_sqkm",
        "grid_cell",
        "grid_cell",
        "intersections_per_km2",
    ),
)


def _make(
    slug: str,
    name: str,
    attribute_key: str,
    feature_type_slug: str,
    result_grain: str,
    unit: str,
) -> Any:
    """Like access_scores._make: bind the kernel at module scope
    BEFORE decorating so ``implementation_ref`` resolves to a real
    importable module attribute (and not an opaque closure ref)."""

    def _kernel(
        ctx: IndicatorContext,
        inputs: dict[str, Any],
        params: Any,
    ) -> Iterable[IndicatorResultRow]:
        return _passthrough_kernel(ctx, inputs, params)

    _kernel.__module__ = __name__
    _kernel.__name__ = slug
    _kernel.__qualname__ = slug
    globals()[slug] = _kernel

    return indicator(
        slug=slug,
        name=name,
        description=(
            f"Pass-through indicator: surfaces the {attribute_key!r} "
            f"observation on {feature_type_slug!r} as an indicator "
            "result so downstream composites can read it via "
            "IndicatorResultInput. No transformation."
        ),
        category="density",
        version="1",
        computation_kind="direct",
        result_grain=result_grain,
        value_type="numeric",
        unit=unit,
        valid_min=0.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(
                attribute_key=attribute_key,
                feature_type_slug=feature_type_slug,
            ),
        },
    )(_kernel)


_REGISTERED = tuple(_make(*entry) for entry in _DENSITIES)

__all__ = ["_REGISTERED"]
