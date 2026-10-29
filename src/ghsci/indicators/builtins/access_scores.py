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

All 5 indicators share the same kernel shape, the same
``AccessScoreParams`` (threshold + slope), and differ only in:

- ``slug`` (the indicator name)
- ``name`` (human label)
- the ``dependency_indicator_slug`` of the upstream distance producer

Adding a new "access to X" indicator is one declaration block.
"""

from __future__ import annotations

import math
from typing import Any

from ghsci.indicators._metric_labels import MetricLabel
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._params import AccessScoreParams
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultInput,
)


def _score_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: AccessScoreParams,
) -> IndicatorResultBatch:
    """Shared kernel body for every Family-1 indicator.

    Reads ``inputs['distance_m']`` (the upstream distance producer's
    per-feature values) and applies the scoring method selected by
    ``params.scoring``: ``binary`` (1 if d ≤ threshold_m else 0, published
    default) or ``soft_threshold`` (sigmoid) — ``binary_access_score`` and
    ``soft_threshold_score`` over the whole column, one score per sample point.
    """
    # IndicatorResultInput(projection="values_with_nulls") delivers
    # inputs["distance_m"] as dict[FeatureId, float | None]: an origin that
    # exists but can't reach the destination appears with a None distance. Both
    # kernels map None → 0 (binary_access_score(None) == soft_threshold_score(
    # None) == 0.0), so the unreachable origin scores 0 and is counted in the
    # grid mean — the "unify on 0" rule, matching legacy parity. (GTFS-absent is
    # handled by *not scheduling* the pt_gtfs_* chain, not by null rows.) The one
    # exception is a category NO origin reaches, below.
    import numpy as np

    distances = inputs["distance_m"]
    d = np.array(list(distances.values()), dtype=np.float64)  # None -> NaN
    # Legacy's ``binary_access_score`` hands back the whole column as NaN when no origin
    # reaches the category; every other methodology scores those origins 0.
    if ctx.methodology.absent_category_score == "nan" and not np.isfinite(d).any():
        return IndicatorResultBatch(
            feature_ids=list(distances),
            values=[0.0] * d.size,
            nulls=[True] * d.size,
            null_lineage_json={"reason": "category_unreachable_everywhere"},
        )
    return IndicatorResultBatch(
        feature_ids=list(distances), values=score_array(d, params).tolist()
    )


def score_array(d: Any, params: AccessScoreParams) -> Any:
    """The 0-1 access score of each distance in ``d`` (NaN, infinite or negative
    distances score 0.0) under ``params.scoring``. One function for the sample-point
    scores and for the grid access that averages them, so the two cannot drift."""
    import numpy as np

    usable = np.isfinite(d) & (d >= 0)
    if params.scoring == "binary":
        return np.where(usable & (d <= params.threshold_m), 1.0, 0.0)
    with np.errstate(invalid="ignore"):
        exponent = params.slope * (d - params.threshold_m) / params.threshold_m
    scored = usable & ~(exponent > 700)  # exp() would overflow: score 0.0
    scores = np.zeros(d.size)
    # math.exp per value, as soft_threshold_score calls it: numpy's exp
    # is not the platform's in the last bit.
    exp = np.array(list(map(math.exp, exponent[scored].tolist())), dtype=float)
    scores[scored] = 1.0 / (1.0 + exp)
    return scores


# Manifest used to instantiate each Family-1 indicator. Keeping the
# decorator metadata in a list (rather than 8 hand-copied blocks)
# makes the family's structure obvious at a glance and a new
# indicator is one row. (slug, name, upstream distance-producer slug).
_FAMILY_1: tuple[tuple[str, str, str, MetricLabel], ...] = (
    (
        "sp_access_fresh_food_market_score",
        "Sample-point access to fresh food market",
        "sp_distance_fresh_food_market_m",
        MetricLabel(
            label="Access to a fresh food market",
            summary="A fresh food market or supermarket within a 500 m walk.",
            unit_label="% with access",
            grid_unit_label="access score (0–100)",
            topic="access",
        ),
    ),
    (
        "sp_access_convenience_score",
        "Sample-point access to convenience store",
        "sp_distance_convenience_m",
        MetricLabel(
            label="Access to a convenience store",
            summary="A convenience store within a 500 m walk.",
            unit_label="% with access",
            grid_unit_label="access score (0–100)",
            topic="access",
        ),
    ),
    (
        "sp_access_pt_osm_any_score",
        "Sample-point access to public transport (OSM)",
        "sp_distance_public_transport_osm_m",
        MetricLabel(
            label="Access to public transport (mapped stops)",
            summary="Any mapped public transport stop within a 500 m walk.",
            unit_label="% with access",
            grid_unit_label="access score (0–100)",
            topic="access",
        ),
    ),
    (
        "sp_access_public_open_space_any_score",
        "Sample-point access to public open space (any size)",
        "sp_distance_public_open_space_any_m",
        MetricLabel(
            label="Access to public open space",
            summary="A public open space of any size within a 500 m walk.",
            unit_label="% with access",
            grid_unit_label="access score (0–100)",
            topic="access",
        ),
    ),
    (
        "sp_access_pt_gtfs_any_score",
        "Sample-point access to public transport (GTFS, any frequency)",
        "sp_distance_pt_stop_m",
        MetricLabel(
            label="Access to timetabled public transport",
            summary="A timetabled public transport stop within a 500 m walk.",
            unit_label="% with access",
            grid_unit_label="access score (0–100)",
            topic="access",
        ),
    ),
    (
        "sp_access_public_open_space_large_score",
        "Sample-point access to large public open space",
        "sp_distance_public_open_space_large_m",
        MetricLabel(
            label="Access to a large public open space",
            summary="A public open space larger than 1.5 hectares within a 500 m walk.",
            unit_label="% with access",
            grid_unit_label="access score (0–100)",
            topic="access",
        ),
    ),
    (
        "sp_access_pt_gtfs_freq_30_score",
        "Sample-point access to public transport (GTFS, headway <=30min)",
        "sp_distance_pt_stop_headway_le_30_m",
        MetricLabel(
            label="Public transport every 30 minutes or better",
            summary="A stop with service every 30 minutes or better, within a 500 m walk.",
            unit_label="% with access",
            grid_unit_label="access score (0–100)",
            topic="access",
        ),
    ),
    (
        "sp_access_pt_gtfs_freq_20_score",
        "Sample-point access to public transport (GTFS, headway <=20min)",
        "sp_distance_pt_stop_headway_le_20_m",
        MetricLabel(
            label="Public transport every 20 minutes or better",
            summary="A stop with service every 20 minutes or better, within a 500 m walk.",
            unit_label="% with access",
            grid_unit_label="access score (0–100)",
            topic="access",
        ),
    ),
)


def _build(row: tuple[str, str, str, MetricLabel]) -> tuple[dict[str, Any], KernelBody]:
    """The ``indicator(...)`` kwargs + shared kernel body for one Family-1 entry.
    The per-slug importable-attribute install is handled by
    ``register_from_table``."""
    slug, name, dependency_slug, publication = row
    kwargs = dict(
        slug=slug,
        publication=publication,
        name=name,
        description=(
            "Accessibility score computed from the upstream distance producer "
            f"{dependency_slug!r}. Default ``binary`` scoring (published GHSCI "
            "v0): 1 if the nearest destination is within the threshold, else 0. "
            "``soft_threshold`` (Higgs et al. 2019 sigmoid) is opt-in. Score in "
            "[0, 1]."
        ),
        category="accessibility",
        version="1",
        computation_kind="composite",
        result_grain="sample_point",
        result_storage="intermediate",
        value_type="numeric",
        unit="score_0_1",
        valid_min=0.0,
        valid_max=1.0,
        aggregation_method="mean",
        inputs={
            "distance_m": IndicatorResultInput(
                dependency_indicator_slug=dependency_slug,
                projection="values_with_nulls",
            ),
        },
        parameters=AccessScoreParams,
    )
    return kwargs, _score_kernel


# Materialize all 5 indicators at import; the decorator registers each into
# ``indicator_registry``.
_REGISTERED = register_from_table(_FAMILY_1, _build, module=__name__)

__all__ = ["_REGISTERED"]
