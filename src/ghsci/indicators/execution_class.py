"""Physical execution class of an indicator — declared, and as actually resolved.

An indicator's *declared* class is what its decorator promises: a grouped
`IndicatorResultInput` with an aggregation is a relational rollup, a grouped
`FeatureInput(aggregation="count")` is a relational count, anything else runs in
a kernel. That string is the unit the certification harness budgets against, so
it is stable and its formatting is a contract (see
`docs/architecture/24_INDICATOR_PERFORMANCE.md`).

The *observed* class is what input resolution actually did. These can disagree:
`_input_resolver` silently degrades from a SQL pushdown to materialising Python
rows whenever a declaration shape is unsupported — an unsupported `grouped_by`,
a scenario, an input kind it cannot digest. Before this module existed, that
degradation was invisible: an indicator could quietly take an O(input rows) path
and every test still passed.

So the two derivations are kept deliberately independent, and their disagreement
*is* the signal. Collapsing `observed_execution_class` into a wrapper over
`execution_class_for_spec` would delete the guarantee while looking like a
simplification.

A degraded class is the declared class plus a ``.python`` suffix, so a
non-degraded run is byte-identical to the declared string and the committed
baselines keep matching.

Leaf module by construction: it imports the decorator and IDL types only — never
the registry (which triggers the builtins side-effect import) and never a
storage adapter.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Literal

from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import FeatureInput, IndicatorResultInput

InputStrategy = Literal[
    # FeatureInput
    "feature_ids_pushdown",
    "feature_ids_materialized",
    "feature_spatial_pushdown",
    "feature_spatial_materialized",
    "feature_points_pushdown",
    "feature_points_materialized",
    "feature_count_pushdown",
    "feature_count_python",
    "feature_parent_pushdown",
    "feature_parent_python",
    "feature_rows_flat",
    "feature_rows_grouped",
    # ObservationInput
    "observation_values_pushdown",
    "observation_rows_flat",
    "observation_rows_grouped",
    # FeatureAttributeInput
    "feature_attribute_values",
    "feature_attribute_grouped",
    # IndicatorResultInput
    "rollup_pushdown",
    "rollup_python",
    "rollup_values",
    "rollup_weighted",
    "ephemeral_rollup",
    "ephemeral_values",
    "result_values_pushdown",
    "result_rows_flat",
    "result_rows_grouped",
    "upstream_empty",
]
"""How one declared input was actually resolved.

``*_pushdown`` means the work happened in SQL (for a value on the grid, in reading its
layer) and no per-row Python object was built for it; ``*_materialized`` /
``*_rows_*`` / ``rollup_python`` / ``feature_count_python`` mean rows came back into
Python. The distinction is the whole point — see the module docstring. ``rollup_weighted``
is the one way a population-weighted mean runs, and ``rollup_values`` the one way a mean
of a result on the grid does: in Python, on maps of values.
"""

_DEGRADED_SUFFIX = ".python"

_ROLLUP_STRATEGIES = frozenset(
    {
        "rollup_pushdown",
        "rollup_python",
        "rollup_values",
        "rollup_weighted",
        "ephemeral_rollup",
    }
)

_PYTHON_ROLLUP_STRATEGIES = frozenset({"rollup_python", "ephemeral_rollup"})
"""Rollups whose aggregation ran in Python where another runs as a SQL aggregate.

``rollup_python`` is a genuine degradation (a scenario overlay the pushdown
cannot express). ``ephemeral_rollup`` is by design — its upstream is a compute
intermediate with no rows to aggregate in SQL — but it earns the same
``.python`` label, because the label answers "did per-row work happen in
Python?" and here it did. A class that claimed a pushdown would send the next
person profiling this looking for a query that is not issued."""

_ROWS_STRATEGIES: dict[tuple[str, bool], InputStrategy] = {
    ("feature", False): "feature_rows_flat",
    ("feature", True): "feature_rows_grouped",
    ("observation", False): "observation_rows_flat",
    ("observation", True): "observation_rows_grouped",
    ("result", False): "result_rows_flat",
    ("result", True): "result_rows_grouped",
}


def rows_strategy(kind: str, *, grouped: bool) -> InputStrategy:
    """Label for the shared row-materialising path.

    ``_grouped_or_flat`` serves three input kinds and cannot tell which it has
    from its own arguments, so callers name the kind rather than the resolver
    re-deriving a pushdown predicate it already evaluated.
    """
    try:
        return _ROWS_STRATEGIES[(kind, grouped)]
    except KeyError:  # pragma: no cover - programming error
        raise ValueError(f"unknown row strategy kind {kind!r}") from None


def execution_class_for_spec(spec: IndicatorSpec) -> str:
    """Stable physical-workload class used by reports and regression gates.

    Derived from the declaration alone. The returned strings are a contract:
    `certify_indicator_execution.compare_reports` requires equality against the
    committed baselines, and `_thresholds_for_execution_class` branches on the
    literal ``"relational_rollup.weighted_mean"`` — reformatting one silently
    drops that class back to default budgets.
    """
    inputs = tuple(spec.inputs.values())
    grouped_results = [
        item
        for item in inputs
        if isinstance(item, IndicatorResultInput)
        and item.grouped_by is not None
        and item.aggregation is not None
    ]
    if grouped_results:
        aggregations = sorted({str(item.aggregation) for item in grouped_results})
        return "relational_rollup." + "+".join(aggregations)
    if any(
        isinstance(item, FeatureInput)
        and item.grouped_by is not None
        and item.aggregation == "count"
        for item in inputs
    ):
        return "relational_feature.count"
    return f"kernel.{spec.computation_kind}.{spec.result_grain}"


def observed_execution_class(
    spec: IndicatorSpec, strategies: Mapping[str, InputStrategy]
) -> str:
    """The class the *resolved* plan actually executed as.

    Same precedence and same strings as :func:`execution_class_for_spec`, plus a
    ``.python`` suffix when the aliases that define the class came back as rows.

    ``strategies`` is keyed by input alias. Aliases the resolver skipped (a
    weighted mean's weight and multiplier, consumed by the aggregation itself)
    are simply absent, which is why this reads the strategy map rather than
    re-walking ``spec.inputs``.
    """
    rollup_aliases = [
        alias for alias, s in strategies.items() if s in _ROLLUP_STRATEGIES
    ]
    if rollup_aliases:
        aggregations = sorted(
            {
                str(getattr(spec.inputs[alias], "aggregation", None))
                for alias in rollup_aliases
                if alias in spec.inputs
            }
        )
        degraded = any(
            strategies[a] in _PYTHON_ROLLUP_STRATEGIES for a in rollup_aliases
        )
        base = "relational_rollup." + "+".join(aggregations)
        return base + (_DEGRADED_SUFFIX if degraded else "")

    count_aliases = [
        alias
        for alias, declared in spec.inputs.items()
        if isinstance(declared, FeatureInput)
        and declared.grouped_by is not None
        and declared.aggregation == "count"
        and alias in strategies
    ]
    if count_aliases:
        degraded = any(strategies[a] != "feature_count_pushdown" for a in count_aliases)
        return "relational_feature.count" + (_DEGRADED_SUFFIX if degraded else "")

    return f"kernel.{spec.computation_kind}.{spec.result_grain}"


def execution_class_counter_name(execution_class: str) -> str:
    """Counter-safe form of a class string.

    Dots separate a phase from its nested breakdown in the telemetry model, so
    they must not appear in a counter name.
    """
    return re.sub(r"[^a-z0-9_]+", "_", execution_class.lower()).strip("_")


__all__ = [
    "InputStrategy",
    "execution_class_counter_name",
    "execution_class_for_spec",
    "observed_execution_class",
    "rows_strategy",
]
