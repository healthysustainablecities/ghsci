"""Family 2 (sample-point) + Family 2-gc (grid-cell) densities.

Per ``docs/architecture/11_INDICATOR_CATALOG.md`` (catalog
realigned to actual loader contract):

- **Family 2** (sample_point grain, 2): pass through the
  pre-computed neighbourhood-density observations from
  ``AccessibilityLoader``. Pattern B (``passthrough_obs``) — no
  transformation, just expose the loader observation as an
  indicator so downstream composites can chain via
  ``IndicatorResultInput``.

- **Family 2-gc** (grid_cell grain, 2): grid-cell mean of the
  sample-point counterparts. ``grouped_by="grid_cell"`` on the
  Family-2 upstream IndicatorResults; Pattern E (``grouped_mean``).
  Same shape as Family 4 ``local_walkability``.

  Catalog v1.0 originally framed these as "pass-through of
  grid-cell observations" against ``population_per_sqkm`` /
  ``intersection_density_per_sqkm`` keys. No loader produces
  those keys at grid_cell grain (RasterGridLoader emits
  ``population_total`` count, not density; AccessibilityLoader
  emits density at sample_point grain only). The realignment
  matches v0's actual behavior: per-grid-cell average of
  sample-point neighbourhood densities, fed into Family 5.3/5.4
  population-weighted regional aggregations.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ghsci.indicators.builtins._kernels import passthrough_obs
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
    ObservationInput,
)

# ---- Family 2 — sample-point pass-throughs (Pattern B) -------------


def _passthrough_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    yield from passthrough_obs(inputs["obs"])


# (slug, name, upstream attribute_key, unit)
_FAMILY_2: tuple[tuple[str, str, str, str], ...] = (
    (
        "sp_local_nh_avg_pop_density",
        "Sample-point local neighbourhood average population density",
        "population_within_1000m_network_per_sqkm",
        "people_per_km2",
    ),
    (
        "sp_local_nh_avg_intersection_density",
        "Sample-point local neighbourhood average intersection density",
        "intersection_density_within_1000m_network_per_sqkm",
        "intersections_per_km2",
    ),
)


def _make_sample_point_passthrough(
    slug: str, name: str, attribute_key: str, unit: str
) -> Any:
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
            "observation on 'sample_point' as an indicator result so "
            "downstream composites can read it via IndicatorResultInput."
        ),
        category="density",
        version="1",
        computation_kind="direct",
        result_grain="sample_point",
        value_type="numeric",
        unit=unit,
        valid_min=0.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(
                attribute_key=attribute_key,
                feature_type_slug="sample_point",
            ),
        },
    )(_kernel)


# ---- Family 2-gc — grid-cell aggregations of Family 2 (Pattern E) --


def _grid_aggregation_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    """Same shape as Family 4 ``local_walkability``: per-grid-cell
    mean of the sample-point upstream's values. Routed through the
    SQL-pushdown path declared by ``aggregation='mean'`` on the input;
    the worker delivers ``inputs['sp_density']`` as
    ``dict[grid_cell_id, mean_value]``."""
    for parent_id, mean_value in inputs["sp_density"].items():
        yield IndicatorResultRow(feature_id=parent_id, value=float(mean_value))


# (slug, name, upstream sample-point indicator slug, unit)
_FAMILY_2_GC: tuple[tuple[str, str, str, str], ...] = (
    (
        "local_nh_population_density",
        "Grid-cell mean local-neighbourhood population density",
        "sp_local_nh_avg_pop_density",
        "people_per_km2",
    ),
    (
        "local_nh_intersection_density",
        "Grid-cell mean local-neighbourhood intersection density",
        "sp_local_nh_avg_intersection_density",
        "intersections_per_km2",
    ),
)


def _make_grid_aggregation(slug: str, name: str, upstream_slug: str, unit: str) -> Any:
    def _kernel(
        ctx: IndicatorContext,
        inputs: dict[str, Any],
        params: Any,
    ) -> Iterable[IndicatorResultRow]:
        return _grid_aggregation_kernel(ctx, inputs, params)

    _kernel.__module__ = __name__
    _kernel.__name__ = slug
    _kernel.__qualname__ = slug
    globals()[slug] = _kernel

    return indicator(
        slug=slug,
        name=name,
        description=(
            f"Grid-cell mean of upstream {upstream_slug!r} sample-point "
            "results, grouped via direct parent containment "
            "(sample_point.parent_type_slug='grid_cell')."
        ),
        category="density",
        version="1",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit=unit,
        valid_min=0.0,
        aggregation_method="weighted_mean",
        inputs={
            "sp_density": IndicatorResultInput(
                dependency_indicator_slug=upstream_slug,
                grouped_by="grid_cell",
                aggregation="mean",
            ),
        },
    )(_kernel)


_REGISTERED = (
    *(_make_sample_point_passthrough(*entry) for entry in _FAMILY_2),
    *(_make_grid_aggregation(*entry) for entry in _FAMILY_2_GC),
)

__all__ = ["_REGISTERED"]
