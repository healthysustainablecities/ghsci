"""Family 1 — sample-point access scores, one per routed destination.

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

They share one kernel, one ``AccessScoreParams`` (threshold + slope) and one
scoring function (:func:`score_array`, which the grid scores use too), and are
generated from the destination registry (``destinations.ROUTED``): a new "access
to X" is a registry row, not a declaration here.
"""

from __future__ import annotations

import math
from typing import Any, cast

from ghsci.indicators._metric_labels import MetricLabel, Topic
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._params import AccessScoreParams
from ghsci.indicators.builtins.destinations import (
    ROUTED,
    Access,
    Destination,
    distance_slug,
    score_slug,
)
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


def _build(dest: Destination) -> tuple[dict[str, Any], KernelBody]:
    """The ``indicator(...)`` kwargs + shared kernel body for one routed
    destination. The per-slug importable-attribute install is handled by
    ``register_from_table``."""
    access = cast(Access, dest.access)
    dependency_slug = distance_slug(dest.key)
    kwargs = dict(
        slug=score_slug(dest.key),
        publication=MetricLabel(
            label=access.label,
            summary=access.summary,
            unit_label="% with access",
            grid_unit_label="access score (0–100)",
        ),
        name=f"Sample-point access to {access.phrase}",
        description=(
            "Accessibility score computed from the upstream distance producer "
            f"{dependency_slug!r}. Default ``binary`` scoring (published GHSCI "
            "v0): 1 if the nearest destination is within the threshold, else 0. "
            "``soft_threshold`` (Higgs et al. 2019 sigmoid) is opt-in. Score in "
            "[0, 1]."
        ),
        category=Topic.ACCESS,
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


# Materialize one score per routed destination at import; the decorator registers
# each into ``indicator_registry``.
_REGISTERED = register_from_table(ROUTED, _build, module=__name__)

__all__ = ["_REGISTERED"]
