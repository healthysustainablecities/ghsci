"""Shared kernel helpers for the v1 builtin indicators.

Per ``docs/architecture/M10_INDICATOR_DESIGN.md`` §5: the catalog
indicators decompose into recurring pure-functional patterns.
Each pattern is implemented here once; per-indicator decorator
declarations in ``access_scores.py`` / ``composites.py`` and the
generated rollups in ``_rollups.py`` wire their inputs to the
corresponding helper.

These helpers are pure: no I/O, no repository access, deterministic
output for given inputs. Tested in isolation against hand-computed
expected values (``tests/unit/test_indicator_kernels.py``).

Per-element helpers return an ``IndicatorResultBatch`` (one array per
result, not a row object per feature); the grouping helpers yield
``IndicatorResultRow``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from ghsci.indicators._weights import (
    ANALYSIS_REGION_OVERLAP_ATTRIBUTE,
    validated_multiplier,
    validated_population_weight,
)
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultRow,
)

type CompositeInput = list[Any] | dict[Any, float | None]

# ---- Pattern A: binary access score (Family 1 default) -------------


def binary_access_score(
    distance_m: float | None,
    *,
    threshold_m: float,
) -> float:
    """Binary accessibility score: 1 if reachable within
    ``threshold_m`` network distance, 0 otherwise.

    Reproduces legacy v0's ``setup_sp.binary_access_score`` (the
    formula actually used in the published GHSCI 25-city study,
    Boeing et al. 2022). Counterintuitively the legacy code carries
    soft / cumulative-Gaussian alternatives in the source but
    only ``binary_access_score`` is wired into
    ``_11_neighbourhood_analysis.calculate_sample_point_access_scores``.

    Same numeric-corruption guards as ``soft_threshold_score``:
    None / non-finite / negative distance → 0.0.

    8 callers (Family 1: every sample-point access score, under the
    default ``scoring="binary"`` branch).
    """
    if distance_m is None:
        return 0.0
    d = float(distance_m)
    if not math.isfinite(d) or d < 0:
        return 0.0
    return 1.0 if d <= threshold_m else 0.0


# ---- Pattern A: soft-threshold score (Family 1 modern) -------------


def soft_threshold_score(
    distance_m: float | None,
    *,
    threshold_m: float,
    slope: float,
) -> float:
    """Soft-threshold accessibility score per Higgs et al. 2019.

    ``score = 1 / (1 + exp(slope * (d - T) / T))``

    - At ``d == 0`` → ~1.0 (full access).
    - At ``d == threshold_m`` → 0.5.
    - At ``d == 2 * threshold_m`` → ~0.007 with slope=5.
    - ``None`` / non-finite (``NaN``, ``+Inf``, ``-Inf``) distance
      → 0.0. Non-finite is treated as data corruption / "feature
      unreachable" rather than allowed into the formula, where
      ``-Inf`` would otherwise yield perfect access — the worst
      possible failure mode for corrupted distance data.

    Defaults in ``AccessScoreParams`` (``threshold_m=500``,
    ``slope=5.0``) match the legacy GHSCI v0 catalog.

    8 callers (Family 1: every sample-point access score).
    """
    if distance_m is None:
        return 0.0
    d = float(distance_m)
    if not math.isfinite(d) or d < 0:
        # Negative distance is physically impossible; treat as
        # corrupted data and fail closed (0.0). Without this guard,
        # a corrupted value like -1e9 would pass the finite check
        # and produce ~1.0 (full access), the same failure mode as
        # the -Inf bypass that triggered the round-3 fix.
        return 0.0
    exponent = slope * (d - threshold_m) / threshold_m
    # exp() can overflow for very large positive exponents; clamp
    # the score numerically rather than letting it raise.
    if exponent > 700:
        return 0.0
    return 1.0 / (1.0 + math.exp(exponent))


# ---- Pattern C: element-wise composition (Family 3.1, 3.2) ---------


def _index_by_feature(
    input_rows_by_alias: dict[str, CompositeInput],
) -> dict[Any, dict[str, float]]:
    """Build ``{feature_id: {alias: numeric_value}}`` across all
    inputs. Rows with ``value_numeric is None`` or non-finite
    (NaN/Inf) are skipped — letting them through would poison
    composite indicators silently (max/sum/weighted-mean of a NaN
    produces NaN downstream). Alignment is done at the consuming
    caller (rows appear in the result only if EVERY alias
    contributed a finite value).

    Slice 10: each alias's value may be either a list of Pydantic
    ``IndicatorResultRow`` objects (legacy path) OR a
    ``dict[FeatureId, float]`` (from ``IndicatorResultInput
    (projection='values')``). Both shapes are accepted; the dict
    form skips Pydantic materialisation entirely.
    """
    by_feature: dict[Any, dict[str, float]] = {}
    for alias, rows in input_rows_by_alias.items():
        if isinstance(rows, dict):
            # Slice 10 fast path: pre-projected dict[FeatureId, float].
            for fid, v in rows.items():
                if v is None:
                    continue
                fv = float(v)
                if not math.isfinite(fv):
                    continue
                by_feature.setdefault(fid, {})[alias] = fv
        else:
            for r in rows:
                v = r.value_numeric
                if v is None:
                    continue
                fv = float(v)
                if not math.isfinite(fv):
                    continue
                by_feature.setdefault(r.feature_id, {})[alias] = fv
    return by_feature


def _column(rows: CompositeInput) -> tuple[list[Any], Any]:
    """An input's feature ids and float64 values, NaN for a null."""
    import numpy as np

    if isinstance(rows, dict):
        return list(rows), np.array(list(rows.values()), dtype=np.float64)
    return (
        [r.feature_id for r in rows],
        np.array([r.value_numeric for r in rows], dtype=np.float64),
    )


def _aligned(input_rows_by_alias: dict[str, CompositeInput]) -> tuple[list[Any], Any]:
    """``(feature_ids, values)`` with ``values[a, i]`` alias ``a``'s finite
    value for feature ``i`` and NaN where it has none, in
    :func:`_index_by_feature`'s order: aliases in order, each feature where it
    first gets a finite value.

    Inputs that are dicts over the same keys in the same order — every
    sample-point intermediate of one run — align as arrays; anything else goes
    through :func:`_index_by_feature` itself."""
    import numpy as np

    columns = [_column(rows) for rows in input_rows_by_alias.values()]
    if not columns:
        return [], np.empty((0, 0))
    ids = columns[0][0]
    if all(isinstance(rows, dict) for rows in input_rows_by_alias.values()) and all(
        other == ids for other, _ in columns[1:]
    ):
        values = np.array([column for _, column in columns], dtype=np.float64)
        finite = np.isfinite(values)
        seen = np.zeros(len(ids), dtype=bool)
        order = []
        for alias_finite in finite:
            order.append(np.flatnonzero(alias_finite & ~seen))
            seen |= alias_finite
        positions = np.concatenate(order)
        return (
            [ids[i] for i in positions.tolist()],
            np.where(finite, values, np.nan)[:, positions],
        )
    by_feature = _index_by_feature(input_rows_by_alias)
    aliases = list(input_rows_by_alias)
    values = np.full((len(aliases), len(by_feature)), np.nan)
    for i, alias_values in enumerate(by_feature.values()):
        for a, alias in enumerate(aliases):
            if alias in alias_values:
                values[a, i] = alias_values[alias]
    return list(by_feature), values


def _complete(
    input_rows_by_alias: dict[str, CompositeInput],
) -> tuple[list[Any], Any]:
    """Features with a finite value in EVERY alias, and one row of values per
    alias (a plain list, in alias order) over those features."""
    import numpy as np

    ids, values = _aligned(input_rows_by_alias)
    present = np.flatnonzero(np.all(~np.isnan(values), axis=0)).tolist()
    return [ids[i] for i in present], values[:, present]


def sum_components(
    input_rows_by_alias: dict[str, CompositeInput],
) -> IndicatorResultBatch:
    """Per ``feature_id`` present in EVERY input alias, the builtin
    ``sum`` of its values in alias order.

    Used by Family 3.2 ``sp_daily_living_score`` under its default
    ``formula="sum"``: sums three binary access scores
    (fresh_food_market + convenience + pt_any), range 0–3.

    Same alignment rule as ``element_wise_weighted_mean``: features
    missing from any alias are dropped (the composite cannot
    report a sum if a component is absent — would silently
    under-count).
    """
    ids, values = _complete(input_rows_by_alias)
    return IndicatorResultBatch(
        feature_ids=ids, values=list(map(sum, zip(*values.tolist(), strict=True)))
    )


_RELATIONSHIPS = {
    ">=": lambda v, c: v >= c,
    ">": lambda v, c: v > c,
    "<=": lambda v, c: v <= c,
    "<": lambda v, c: v < c,
}


def threshold_flag(
    rows: CompositeInput,
    *,
    relationship: str,
    criteria: float,
) -> IndicatorResultBatch:
    """Per feature, 100 where ``value <relationship> criteria`` holds, else 0.

    A non-finite value flags 0, as legacy GHSCI's report shares
    (``_utils.evaluate_threshold_pct``: a pandas query) leave a NaN cell out
    of the numerator but keep its population in the denominator. The
    population-weighted regional mean of the flag is then that share.
    """
    import numpy as np

    ids, values = _column(rows)
    with np.errstate(invalid="ignore"):
        meets = _RELATIONSHIPS[relationship](values, criteria)
    return IndicatorResultBatch(
        feature_ids=ids, values=np.where(meets, 100.0, 0.0).tolist()
    )


def element_wise_max(
    input_rows_by_alias: dict[str, CompositeInput],
) -> IndicatorResultBatch:
    """Per ``feature_id`` present in EVERY input alias, ``max(values)``:
    the first alias holding the largest value, as the builtin ``max`` picks.

    Features that are missing from any one alias are dropped (the
    composite cannot report a maximum if a component is absent).

    Callers: Family 3.1 ``sp_access_pt_any_score`` (max of OSM-PT and
    GTFS-PT access score per sample point) and its grid counterpart.
    """
    import numpy as np

    ids, values = _complete(input_rows_by_alias)
    if not len(values):
        return IndicatorResultBatch(feature_ids=[], values=[])
    best = values[0]
    for alias_values in values[1:]:
        best = np.where(alias_values > best, alias_values, best)
    return IndicatorResultBatch(feature_ids=ids, values=best.tolist())


def element_wise_weighted_mean(
    input_rows_by_alias: dict[str, CompositeInput],
    *,
    weights: dict[str, float],
) -> IndicatorResultBatch:
    """Per ``feature_id`` present in EVERY input alias, the weighted mean
    ``sum(w[a] * v[a]) / sum(w[a])`` over aliases, each sum the builtin
    ``sum`` in alias order.

    Validates that ``weights`` covers exactly the input aliases
    (extra/missing weights are an authoring error). Weights must be
    non-negative; ``sum(weights) > 0`` is required.

    1 caller: Family 3.2 ``sp_daily_living_score`` (weighted mean of
    fresh_food_market / convenience / pt_any / open_space access
    scores; default = equal weights = 0.25 each).
    """
    import numpy as np

    if set(weights.keys()) != set(input_rows_by_alias.keys()):
        raise ValueError(
            "element_wise_weighted_mean: weights keys "
            f"{sorted(weights.keys())!r} must match input aliases "
            f"{sorted(input_rows_by_alias.keys())!r}"
        )
    for w in weights.values():
        if not math.isfinite(w) or w < 0:
            raise ValueError(
                "element_wise_weighted_mean: weights must be finite "
                f"and non-negative, got {w}"
            )
    total_weight = sum(weights.values())
    if total_weight <= 0:
        raise ValueError("element_wise_weighted_mean: sum(weights) must be positive")

    ids, values = _complete(input_rows_by_alias)
    weighted = [
        (weights[alias] * alias_values).tolist()
        for alias, alias_values in zip(input_rows_by_alias, values, strict=True)
    ]
    numerators = np.array(list(map(sum, zip(*weighted, strict=True))), dtype=float)
    return IndicatorResultBatch(
        feature_ids=ids, values=(numerators / total_weight).tolist()
    )


# ---- Pattern D: within-city z-score sum (Family 3.3 default) -------


def within_city_z_sum(
    # Values are Pydantic-row lists or a dict-projection (Slice 10).
    input_rows_by_alias: dict[str, Any],
    *,
    component_aliases: dict[str, str],
) -> IndicatorResultBatch:
    """Per feature, the within-city z-score sum across
    components, mirroring legacy pandas semantics.

    Reproduces legacy v0's
    ``_11_neighbourhood_analysis.calculate_sample_point_indicators``
    (formula ``sum_of_z_scores``):

    .. code-block:: python

        sample_points[var] = (
            (sample_points[columns] - sample_points[columns].mean())
            / sample_points[columns].std()
        ).sum(axis=1)

    Pandas semantics this kernel preserves:

    - ``mean()`` / ``std()`` skip NaN by default; sample sd uses
      ``ddof=1`` (n-1 denominator).
    - If a component column is constant (sd=0) or has < 2 finite
      values, z-scores for THAT component become NaN for every
      feature. The kernel does NOT raise — pandas silently
      propagates NaN.
    - ``sum(axis=1)`` skips NaN with default ``min_count=0``: a
      row missing one component sums the remaining finite
      z-scores; an all-NaN row sums to 0.0.
    - Features with no finite values in any component are still
      emitted (sum of empty = 0.0, matching pandas default).

    Column statistics are the builtin ``sum`` over each component's values
    in input order, the variance over ``(x - mean) ** 2`` (``pow``, which is
    not ``x * x`` in the last bit everywhere); features come out in the
    iteration order of the set of every feature id, added alias by alias.

    This is intentionally permissive — legacy pandas was
    permissive. The opt-in benchmark branch
    (``z_score_sum_against_benchmark``) keeps fail-loud semantics.

    1 caller: Family 3.3 ``sp_walkability_index`` under its default
    ``reference="within_city"``.
    """
    import operator
    from itertools import repeat

    import numpy as np

    if not component_aliases:
        raise ValueError("within_city_z_sum: component_aliases must not be empty")
    missing_aliases = [
        alias
        for alias in component_aliases.values()
        if alias not in input_rows_by_alias
    ]
    if missing_aliases:
        raise ValueError(
            "within_city_z_sum: component_aliases values "
            f"{sorted(set(missing_aliases))!r} are not present as input "
            f"aliases ({sorted(input_rows_by_alias.keys())!r})"
        )

    columns = {
        alias: _column(input_rows_by_alias[alias])
        for alias in component_aliases.values()
    }
    # Universe of feature_ids across all aliases, one row per feature
    # (pandas's full row index of the joined dataframe) — nulls included.
    all_feature_ids: set[Any] = set()
    for ids, _values in columns.values():
        all_feature_ids.update(ids)

    # Pandas semantics for column stats: None / NaN are skipped; +/-Inf
    # participates and poisons std (NaN), so the whole component then
    # contributes nothing — stats None. Constant or < 2 values: None too.
    stats_per_alias: dict[str, tuple[float, float] | None] = {}
    for alias, (_ids, values) in columns.items():
        finite = values[np.isfinite(values)]
        n = finite.size
        if np.isinf(values).any() or n < 2:
            stats_per_alias[alias] = None
            continue
        mean = sum(finite.tolist()) / n
        # Sample standard deviation (ddof=1) — pandas default.
        var = sum(map(operator.pow, (finite - mean).tolist(), repeat(2))) / (n - 1)
        sd = math.sqrt(var)
        stats_per_alias[alias] = None if sd <= 0 else (mean, sd)

    order = list(all_feature_ids)
    first_ids = next(iter(columns.values()))[0]
    if all(isinstance(input_rows_by_alias[a], dict) for a in columns) and all(
        ids == first_ids for ids, _ in columns.values()
    ):
        position = {feature_id: i for i, feature_id in enumerate(first_ids)}
        take = np.fromiter(
            map(position.__getitem__, order), dtype=np.int64, count=len(order)
        )
        z_sum = np.zeros(len(order))
        for alias in component_aliases.values():
            stats = stats_per_alias[alias]
            if stats is None:
                continue  # z-score for this component is NaN
            v = columns[alias][1][take]
            usable = np.isfinite(v)
            z_sum = np.where(usable, z_sum + (v - stats[0]) / stats[1], z_sum)
        return IndicatorResultBatch(feature_ids=order, values=z_sum.tolist())

    per_alias_per_feature = {
        alias: {
            feature_id: value
            for feature_id, value in zip(ids, values.tolist(), strict=True)
            if math.isfinite(value)
        }
        for alias, (ids, values) in columns.items()
    }
    sums: list[float] = []
    for feature_id in order:
        z = 0.0
        for alias in component_aliases.values():
            alias_stats = stats_per_alias[alias]
            if alias_stats is None:
                continue
            v_one = per_alias_per_feature[alias].get(feature_id)
            if v_one is None:
                continue  # this feature's value for this alias is NaN
            z += (v_one - alias_stats[0]) / alias_stats[1]
        sums.append(z)
    return IndicatorResultBatch(feature_ids=order, values=sums)


# ---- Pattern D: z-score sum vs benchmark (Family 3.3 modern) -------


def z_score_sum_against_benchmark(
    input_rows_by_alias: dict[str, CompositeInput],
    *,
    benchmark_obs: list[Any],
    component_aliases: dict[str, str],
) -> IndicatorResultBatch:
    """Per ``feature_id`` present in EVERY component, the builtin ``sum``
    of its z-scores ``Σ_i (v_i − μ_i) / σ_i`` in component order.

    The boundary between catalog component names and per-decorator
    input aliases is explicit: ``component_aliases`` maps
    ``{component_name: input_alias}``. Benchmark stats are looked up
    by component name; values come from
    ``input_rows_by_alias[component_aliases[component]]``.

    Benchmark stats live in ``benchmark_obs`` as a single composite
    observation row whose ``value_json`` carries
    ``{component_name: {"mean": float, "sd": float}}``. Multiple rows
    (e.g. version history) are tolerated; the first row's
    ``value_json`` wins. Missing components, non-finite values, or
    non-positive sd raise ``ValueError``; non-finite values in the
    input rows are dropped (per ``_index_by_feature``).

    1 caller: Family 3.3 ``sp_walkability_index`` — components are
    pop_density, intersection_density, daily_living; benchmark is
    the bundled 25-city Boeing et al. reference (slice 10.5; bootstrap
    in ``walkability_benchmark.py``).
    """
    if not component_aliases:
        raise ValueError(
            "z_score_sum_against_benchmark: component_aliases must not be empty"
        )
    missing_aliases = [
        alias
        for alias in component_aliases.values()
        if alias not in input_rows_by_alias
    ]
    if missing_aliases:
        raise ValueError(
            f"z_score_sum_against_benchmark: component_aliases values "
            f"{sorted(set(missing_aliases))!r} are not present as input "
            f"aliases ({sorted(input_rows_by_alias.keys())!r})"
        )
    if not benchmark_obs:
        raise ValueError(
            "z_score_sum_against_benchmark: no benchmark observations "
            "(walkability bootstrap must run before this indicator)"
        )

    # Filter to rows whose shape matches the bootstrap contract:
    # value_type='object' + dict value_json. Without this, a stale
    # current numeric row (e.g. from a project that ran an older
    # version of the bootstrap before the suffix→composite refactor)
    # OR a duplicate benchmark feature with its own current row
    # could yield multiple matches; selecting [0] would either fail
    # loud OR silently consume stale stats. Per architecture's
    # planner contract, ambiguous benchmark state is a project-
    # config error, not something to paper over by picking one.
    valid_rows = [
        obs
        for obs in benchmark_obs
        if getattr(obs, "value_type", None) == "object"
        and isinstance(getattr(obs, "value_json", None), dict)
    ]
    if not valid_rows:
        raise ValueError(
            "z_score_sum_against_benchmark: no benchmark observation "
            "has value_type='object' with dict value_json (got "
            f"{len(benchmark_obs)} benchmark row(s) — bootstrap may "
            "be stale or unrun)"
        )
    if len(valid_rows) > 1:
        raise ValueError(
            "z_score_sum_against_benchmark: ambiguous benchmark — "
            f"found {len(valid_rows)} current composite observations "
            "for attribute_key='walkability_z_reference'. Project "
            "should have exactly one benchmark feature with one "
            "current composite observation; multiple suggests a "
            "duplicate benchmark feature or stale rows that "
            "bulk_upsert_current_observations did not retire."
        )
    raw = valid_rows[0].value_json

    bench: dict[str, dict[str, float]] = {}
    for component, stats in raw.items():
        if not isinstance(stats, dict):
            continue
        m_raw = stats.get("mean")
        s_raw = stats.get("sd")
        if not isinstance(m_raw, int | float) or not isinstance(s_raw, int | float):
            continue
        m = float(m_raw)
        s = float(s_raw)
        if not (math.isfinite(m) and math.isfinite(s)):
            continue
        bench[component] = {"mean": m, "sd": s}

    for component in component_aliases:
        stats = bench.get(component)
        if stats is None:
            raise ValueError(
                f"z_score_sum_against_benchmark: benchmark value_json "
                f"missing mean+sd for component={component!r}"
            )
        if stats["sd"] <= 0:
            raise ValueError(
                f"z_score_sum_against_benchmark: benchmark sd for "
                f"component={component!r} must be positive, got {stats['sd']}"
            )

    component_input_rows = {
        alias: input_rows_by_alias[alias] for alias in component_aliases.values()
    }
    if len(component_input_rows) < len(component_aliases):
        # Two components read one alias: no feature holds a value per
        # component, so none is complete.
        return IndicatorResultBatch(feature_ids=[], values=[])
    ids, values = _complete(component_input_rows)
    row_of = {
        alias: row for alias, row in zip(component_input_rows, values, strict=True)
    }
    terms = [
        (
            (row_of[component_aliases[component]] - bench[component]["mean"])
            / bench[component]["sd"]
        ).tolist()
        for component in component_aliases
    ]
    return IndicatorResultBatch(
        feature_ids=ids, values=list(map(sum, zip(*terms, strict=True)))
    )


# ---- Pattern E: group-and-mean (Family 4) ---------------------------


def grouped_mean(
    grouped_rows: dict[Any, list[Any]],
) -> Iterable[IndicatorResultRow]:
    """Per group_id (parent feature_id), emit the mean of
    ``value_numeric`` over the children.

    The worker has already done the parent-relationship grouping;
    this kernel just averages each group. Groups whose values are
    all None are skipped.

    5 callers: Family 4 ``pct_access_500m_*_score`` and
    ``local_walkability``.
    """
    for parent_id, rows in grouped_rows.items():
        values: list[float] = []
        for r in rows:
            if r.value_numeric is None:
                continue
            fv = float(r.value_numeric)
            if not math.isfinite(fv):
                continue
            values.append(fv)
        if not values:
            continue
        yield IndicatorResultRow(
            feature_id=parent_id,
            value=sum(values) / len(values),
        )


# ---- Pattern F: group-and-population-weighted-mean (Family 5) ------


def grouped_population_weighted_mean(
    value_grouped: dict[Any, list[Any]],
    weight_grouped: dict[Any, list[Any]],
    multiplier_by_feature: dict[Any, float | None] | None = None,
    *,
    multiplier_attribute_key: str = ANALYSIS_REGION_OVERLAP_ATTRIBUTE,
    keep_null_weights: bool = False,
) -> Iterable[IndicatorResultRow]:
    """Per group_id, the population-weighted mean ``Σ(v·w·m) / Σ(w·m)``.

    This is the **scenario** path. The baseline runs the same arithmetic as a DuckDB
    pushdown (``aggregate_weighted_by_parent``); both obey the rules stated in
    ``ghsci.indicators._weights``, which is the single reference for them. Keep the two
    in step — a scenario whose city number silently disagrees with its baseline is a
    very expensive bug to notice.

    ``multiplier_by_feature`` is each child's ``analysis_region_overlap_fraction``: the
    share of the cell that lies inside the unbuffered analysis region. Population is
    extensive, so a cell half inside brings half its people. ``None`` (no multiplier
    declared) reduces to the plain ``Σ(v·w)/Σw``.

    Participation, and therefore what is checked: a child counts only if it has both a
    finite indicator value and a containment edge into the group. A non-finite value
    excludes it from numerator *and* denominator, and its population is then nobody's
    business. But a child that *does* count and has no population — or no coverage
    fraction — raises. Dropping it (which this function used to do) would quietly
    shrink the city.

    ``keep_null_weights`` is legacy GHSCI's denominator: a child with a null or
    non-finite value is still validated, and its weight still reaches the denominator,
    but it adds nothing to the numerator. A group with no valued child yields no row.
    """
    for group_id, value_rows in value_grouped.items():
        context = (
            f"grouped_population_weighted_mean (scenario path), group_id={group_id!r}"
        )
        weight_by_feature: dict[Any, float | None] = {
            w.feature_id: w.value_numeric for w in weight_grouped.get(group_id, [])
        }
        numerator = 0.0
        denominator = 0.0
        valued = False
        for v_row in value_rows:
            value = None if v_row.value_numeric is None else float(v_row.value_numeric)
            has_value = value is not None and math.isfinite(value)
            if not has_value and not keep_null_weights:
                continue
            # Participating: from here on, missing inputs are errors, not skips.
            # Note the two branches are NOT "multiplier or 1.0" — a *declared*
            # multiplier that resolves to None is a missing attribute and must raise,
            # so the undeclared case is distinguished by the dict being absent, never
            # by a lookup coming back empty.
            weight = validated_population_weight(
                weight_by_feature.get(v_row.feature_id),
                feature_id=v_row.feature_id,
                context=context,
            )
            if multiplier_by_feature is not None:
                weight *= validated_multiplier(
                    multiplier_by_feature.get(v_row.feature_id),
                    feature_id=v_row.feature_id,
                    attribute_key=multiplier_attribute_key,
                    context=context,
                )
            if has_value:
                assert value is not None
                numerator += value * weight
                valued = True
            denominator += weight
        if valued and denominator > 0:
            yield IndicatorResultRow(
                feature_id=group_id,
                value=numerator / denominator,
            )


def aggregated_mean_passthrough(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    """Grid-cell aggregation passthrough shared by Family 2-gc (density) and
    Family 4 (access-score / walkability) grid aggregations — emit one row per
    parent grid_cell.

    The single ``IndicatorResultInput(grouped_by="grid_cell", aggregation="mean")``
    each indicator declares is delivered by the worker ALREADY reduced to
    ``dict[parent_feature_id, mean_value]`` via the SQL-pushdown path, so this just
    re-emits it. (Distinct from :func:`grouped_mean`, which averages a
    ``dict[parent, list[rows]]`` in Python for the scenario-overlay fallback.) The
    input is read by value, so the alias (``sp_density`` / ``sp_scores``) is
    irrelevant — each aggregation indicator declares exactly one upstream.
    The mean passes through unscaled; the value scale is the upstream's
    (the fused grid access kernels emit 0–100 themselves)."""
    (grouped,) = inputs.values()
    for parent_id, mean_value in grouped.items():
        yield IndicatorResultRow(feature_id=parent_id, value=float(mean_value))


__all__ = [
    "aggregated_mean_passthrough",
    "binary_access_score",
    "element_wise_max",
    "element_wise_weighted_mean",
    "grouped_mean",
    "grouped_population_weighted_mean",
    "soft_threshold_score",
    "sum_components",
    "within_city_z_sum",
    "z_score_sum_against_benchmark",
]
