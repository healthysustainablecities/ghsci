"""Family 1 — sample-point access scores (8 indicators).

Per ``docs/architecture/11_INDICATOR_CATALOG.md`` Family 1: each
indicator reads one ``IndicatorResultInput`` (the network distance to
nearest destination, computed by the ``sp_distance_<x>_m`` producer in
``indicators/builtins/accessibility.py``) and runs the soft-threshold
scoring formula from ``_kernels.soft_threshold_score``.

These were ``direct`` indicators reading an ``AccessibilityLoader``
observation; the distance is now a scalar ``direct`` indicator (the Dijkstra is
a computed metric, not an ingested fact), so the scores became ``composite``
consumers of it. The kernel body is unchanged — both the old observation
projection and the new indicator-result projection deliver
``dict[FeatureId, float]``.

All 8 indicators share the same kernel shape, the same
``AccessScoreParams`` (threshold + slope), and differ only in:

- ``slug`` (the indicator name)
- ``name`` (human label)
- the ``dependency_indicator_slug`` of the upstream distance producer

Adding a new "access to X" indicator is one declaration block.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ghsci.indicators.builtins._kernels import soft_threshold_score
from ghsci.indicators.builtins._params import AccessScoreParams
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
)


def _score_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: AccessScoreParams,
) -> Iterable[IndicatorResultRow]:
    """Shared kernel body for every Family-1 indicator.

    Reads ``inputs['distance_m']`` (the upstream distance producer's
    per-feature values), applies ``soft_threshold_score`` per row, yields one
    result row per sample point.
    """
    # IndicatorResultInput(projection="values") delivers inputs["distance_m"]
    # as dict[FeatureId, float] — same shape the former
    # ObservationInput(projection="values") gave, so the kernel is unchanged.
    # NULL distances (no reachable destination) are filtered at the SQL level,
    # so an unreachable sample point gets no score row (soft-threshold "no
    # access"), matching the legacy loader's null-observation behaviour.
    for feature_id, distance_m in inputs["distance_m"].items():
        score = soft_threshold_score(
            distance_m,
            threshold_m=params.threshold_m,
            slope=params.slope,
        )
        yield IndicatorResultRow(feature_id=feature_id, value=score)


# Manifest used to instantiate each Family-1 indicator. Keeping the
# decorator metadata in a list (rather than 8 hand-copied blocks)
# makes the family's structure obvious at a glance and a new
# indicator is one row. (slug, name, upstream distance-producer slug).
_FAMILY_1: tuple[tuple[str, str, str], ...] = (
    (
        "sp_access_fresh_food_market_score",
        "Sample-point access to fresh food market",
        "sp_distance_fresh_food_market_m",
    ),
    (
        "sp_access_convenience_score",
        "Sample-point access to convenience store",
        "sp_distance_convenience_m",
    ),
    (
        "sp_access_pt_osm_any_score",
        "Sample-point access to public transport (OSM)",
        "sp_distance_public_transport_osm_m",
    ),
    (
        "sp_access_public_open_space_any_score",
        "Sample-point access to public open space (any size)",
        "sp_distance_public_open_space_any_m",
    ),
    (
        "sp_access_public_open_space_large_score",
        "Sample-point access to public open space (>=1.5 ha)",
        "sp_distance_public_open_space_large_m",
    ),
    (
        "sp_access_pt_gtfs_any_score",
        "Sample-point access to public transport (GTFS, any frequency)",
        "sp_distance_pt_stop_m",
    ),
    (
        "sp_access_pt_gtfs_freq_30_score",
        "Sample-point access to public transport (GTFS, headway <=30min)",
        "sp_distance_pt_stop_headway_le_30_m",
    ),
    (
        "sp_access_pt_gtfs_freq_20_score",
        "Sample-point access to public transport (GTFS, headway <=20min)",
        "sp_distance_pt_stop_headway_le_20_m",
    ),
)


def _make(slug: str, name: str, dependency_slug: str) -> Any:
    """Build one decorator-wrapped kernel for a Family-1 entry.

    The kernel is bound at module scope (under its slug) BEFORE
    being decorated, so the ``implementation_ref`` the decorator
    derives from ``fn.__module__:fn.__qualname__`` resolves to a
    real importable module attribute. Without this, every spec
    would carry an unimportable closure ref like
    ``..._make.<locals>._kernel`` and the catalog projection would
    be unable to round-trip the implementation pointer.
    """

    def _kernel(
        ctx: IndicatorContext,
        inputs: dict[str, Any],
        params: AccessScoreParams,
    ) -> Iterable[IndicatorResultRow]:
        return _score_kernel(ctx, inputs, params)

    # Install at module scope BEFORE decoration so the decorator
    # stamps the spec with an importable implementation_ref.
    _kernel.__module__ = __name__
    _kernel.__name__ = slug
    _kernel.__qualname__ = slug
    globals()[slug] = _kernel

    return indicator(
        slug=slug,
        name=name,
        description=(
            "Soft-threshold accessibility score (Higgs et al. 2019) "
            f"computed from the upstream distance producer {dependency_slug!r}. "
            "Score in [0, 1]; 1.0 is full access at d=0, 0.5 at d=threshold."
        ),
        category="accessibility",
        version="1",
        computation_kind="composite",
        result_grain="sample_point",
        value_type="numeric",
        unit="score_0_1",
        valid_min=0.0,
        valid_max=1.0,
        aggregation_method="mean",
        inputs={
            "distance_m": IndicatorResultInput(
                dependency_indicator_slug=dependency_slug,
                projection="values",
            ),
        },
        parameters=AccessScoreParams,
    )(_kernel)


# Materialize all 8 indicators at module import. The decorator
# registers each into ``indicator_registry``.
_REGISTERED = tuple(_make(slug, name, dep) for slug, name, dep in _FAMILY_1)

__all__ = ["_REGISTERED"]
