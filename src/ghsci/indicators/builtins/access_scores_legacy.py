"""Family 1 ``__legacy`` — sample-point binary access scores (8).

Per ``docs/architecture/M10_LEGACY_PARITY_PLAN.md``: legacy
indicators reproduce the formulas used in the published GHSCI
25-city study (Liu et al. 2022). Each ``__legacy`` slug is a
distinct catalog entry from its modern counterpart — same input
attribute_key, different scoring formula. The slug encodes the
formula choice so consumers can read the slug and know which
formula produced each value.

Legacy formula (per
``global-indicators/process/subprocesses/setup_sp.py``
``binary_access_score``):
    score = 1 if d ≤ threshold_m else 0

For the modern soft-threshold variants (per Higgs et al. 2019),
see ``access_scores.py`` (no ``__legacy`` suffix).

The 8 legacy slugs share the same kernel + parameter model and
mirror the modern manifest one-for-one — same attribute_keys,
same defaults, just a different formula.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from ghsci.indicators.builtins._kernels import binary_access_score
from ghsci.indicators.builtins._params_legacy import AccessScoreLegacyParams
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
)


def _binary_score_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: AccessScoreLegacyParams,
) -> Iterable[IndicatorResultRow]:
    """Shared kernel for every Family-1 ``__legacy`` indicator.

    Reproduces legacy v0's column-level null propagation per
    ``setup_sp.binary_access_score``:

    .. code-block:: python

        df1 = (df[distance_names] <= threshold).fillna(False).astype(int)
        nulls = df[distance_names].isnull().all()
        df1[nulls.index[nulls]] = np.nan

    Per-row: ``None`` distance → 0 (matches ``fillna(False)``).
    Per-column: if the ENTIRE distance column is null (e.g. a city
    with no GTFS feed for ``sp_access_pt_gtfs_*_score__legacy``),
    the score becomes NaN for every sample point. Without this
    column-level check, v2 would silently report 0% access where
    legacy correctly preserved missing-data state, then poison
    every downstream aggregation with false zeros.
    """
    # IndicatorResultInput(projection="values_with_nulls") delivers
    # inputs["distance_m"] as dict[FeatureId, float | None] — the upstream
    # distance producer's per-feature values WITH the null feature_ids
    # retained, so the all-null-column branch below can fire when an entire
    # destination category is missing (e.g. no GTFS → every
    # sp_distance_pt_stop_m row null). Same shape the former
    # ObservationInput(projection="values_with_nulls") gave; kernel unchanged.
    distances: dict[Any, float | None] = inputs["distance_m"]

    # Pandas .isnull() classifies only None / NaN as null; ±Inf is
    # NOT null. Match that exactly: the all-null branch fires only
    # when every value is None or NaN — never for ±Inf or for
    # negative numbers (those are per-row corruption, handled by
    # binary_access_score's fail-closed → 0).
    def _is_pandas_null(v: Any) -> bool:
        if v is None:
            return True
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return True
        return math.isnan(fv)

    column_is_all_null = all(_is_pandas_null(v) for v in distances.values())
    if distances and column_is_all_null:
        # Legacy: entire distance column is null → emit NaN for
        # every sample point. The IDL requires value=None to carry
        # quality_flag='null'; the worker maps that into the
        # null-value column path.
        for feature_id in distances:
            yield IndicatorResultRow(
                feature_id=feature_id,
                value=None,
                quality_flag="null",
            )
        return
    # At least one value is non-null (finite OR ±Inf — pandas treats
    # both as non-null). Per-row legacy scoring applies: None / NaN
    # still become 0 (matches .fillna(False)). ±Inf and negative
    # numbers become 0 via binary_access_score's fail-closed
    # corruption guard — surfacing 0 access rather than masking the
    # corruption as missing data.
    for feature_id, distance_m in distances.items():
        score = binary_access_score(distance_m, threshold_m=params.threshold_m)
        yield IndicatorResultRow(feature_id=feature_id, value=score)


# Same manifest shape as the modern variants but slugs carry the
# ``__legacy`` suffix. Both legacy and modern read the SAME upstream
# distance producer (``sp_distance_<x>_m``); only the scoring formula
# differs. (slug, name, upstream distance-producer slug).
_FAMILY_1_LEGACY: tuple[tuple[str, str, str], ...] = (
    (
        "sp_access_fresh_food_market_score__legacy",
        "Sample-point access to fresh food market (legacy binary)",
        "sp_distance_fresh_food_market_m",
    ),
    (
        "sp_access_convenience_score__legacy",
        "Sample-point access to convenience store (legacy binary)",
        "sp_distance_convenience_m",
    ),
    (
        "sp_access_pt_osm_any_score__legacy",
        "Sample-point access to public transport, OSM (legacy binary)",
        "sp_distance_public_transport_osm_m",
    ),
    (
        "sp_access_public_open_space_any_score__legacy",
        "Sample-point access to public open space, any size (legacy binary)",
        "sp_distance_public_open_space_any_m",
    ),
    (
        "sp_access_public_open_space_large_score__legacy",
        "Sample-point access to public open space, >=1.5 ha (legacy binary)",
        "sp_distance_public_open_space_large_m",
    ),
    (
        "sp_access_pt_gtfs_any_score__legacy",
        "Sample-point access to public transport, GTFS any (legacy binary)",
        "sp_distance_pt_stop_m",
    ),
    (
        "sp_access_pt_gtfs_freq_30_score__legacy",
        "Sample-point access to public transport, GTFS <=30min headway (legacy binary)",
        "sp_distance_pt_stop_headway_le_30_m",
    ),
    (
        "sp_access_pt_gtfs_freq_20_score__legacy",
        "Sample-point access to public transport, GTFS <=20min headway (legacy binary)",
        "sp_distance_pt_stop_headway_le_20_m",
    ),
)


def _make_legacy(slug: str, name: str, dependency_slug: str) -> Any:
    """Per-indicator decorator factory; same module-scope binding
    pattern as the modern variants for ``implementation_ref``
    resolvability."""

    def _kernel(
        ctx: IndicatorContext,
        inputs: dict[str, Any],
        params: AccessScoreLegacyParams,
    ) -> Iterable[IndicatorResultRow]:
        return _binary_score_kernel(ctx, inputs, params)

    _kernel.__module__ = __name__
    _kernel.__name__ = slug
    _kernel.__qualname__ = slug
    globals()[slug] = _kernel

    return indicator(
        slug=slug,
        name=name,
        description=(
            "Binary accessibility score (legacy v0): 1 if a destination is "
            f"reachable within the threshold network distance ({dependency_slug!r}), "
            "0 otherwise. Reproduces the formula used in the published GHSCI "
            "25-city study (Liu et al. 2022)."
        ),
        category="accessibility",
        version="1-legacy",
        computation_kind="composite",
        result_grain="sample_point",
        value_type="numeric",
        unit="score_0_or_1",
        valid_min=0.0,
        valid_max=1.0,
        aggregation_method="mean",
        inputs={
            "distance_m": IndicatorResultInput(
                dependency_indicator_slug=dependency_slug,
                projection="values_with_nulls",
            ),
        },
        parameters=AccessScoreLegacyParams,
    )(_kernel)


_REGISTERED = tuple(_make_legacy(*entry) for entry in _FAMILY_1_LEGACY)

__all__ = ["_REGISTERED"]
