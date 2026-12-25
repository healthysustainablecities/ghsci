"""Resolve an indicator's declared inputs through the project backend ports.

Extracted from the worker: ``InputResolver.resolve`` maps each declared input
(``FeatureInput`` / ``ObservationInput`` / ``IndicatorResultInput``) to a
``_ResolvedInput`` (the kernel-facing data + the sidecar lineage the fingerprint
needs). Handles the projection pushdowns, the ``grouped_by`` parent-relationship
walk, the mean of a group (in SQL over rows, in Python over a grid layer's values
or a scenario's edges), and the population-weighted mean.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from itertools import repeat
from typing import Any, Literal

from ghsci._hashing import canonical_digest
from ghsci.indicators._ephemeral import (
    EPHEMERAL_LINEAGE_KEY,
    RunScopedEphemeralResults,
)
from ghsci.indicators._values_digest import upstream_identity
from ghsci.indicators._worker_errors import IndicatorWorkerError
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.execution_class import (
    InputStrategy,
    execution_class_counter_name,
    execution_class_for_spec,
    observed_execution_class,
    rows_strategy,
)
from ghsci.indicators.idl import (
    FeatureAttributeInput,
    FeatureInput,
    IndicatorResultInput,
    ObservationInput,
)
from ghsci.indicators.methodology import MethodologyPolicy
from ghsci.indicators.registry import IndicatorRegistry
from ghsci.performance import current_task_performance
from ghsci.storage.errors import GridLayerUnavailable
from ghsci.storage.grid_layers import result_set_values
from ghsci.storage.ids import IndicatorResultSetId, ScenarioId
from ghsci.storage.interfaces.feature import PointFeatures, SpatialFeature
from ghsci.storage.scenario_overlay import grid_values

_log = logging.getLogger("ghsci.indicators.input_resolver")


@dataclass(frozen=True)
class _ResolvedInput:
    """Internal worker shape: resolved input rows + sidecar lineage.

    ``data`` is what the kernel sees (a flat ``list[Row]`` for non-grouped
    inputs, or a ``dict[parent_feature_id, list[Row]]`` for ``grouped_by``).

    ``relationships`` carries the relationship rows used to build the grouping;
    included in the fingerprint payload so a scenario that mutates only
    containment forces a recompute.

    ``weights`` and ``weight_multipliers`` carry the values a ``weighted_mean`` weighed
    by under a scenario: each child's population, and its
    ``analysis_region_overlap_fraction`` when ``weight_multiplier_input`` is set. Both
    aliases are consumed by the aggregation and skipped during resolution, so without
    these a scenario that changed only the people or a fraction would reuse a stale
    result. On the baseline ``database_digests`` says the same.

    ``upstream_result_set`` carries the upstream's result_set row (for
    ``IndicatorResultInput`` only) so the digest of its values
    (``_values_digest.upstream_identity``) flows into the downstream fingerprint.

    ``strategy`` records HOW this alias was resolved — a SQL pushdown or a row
    materialisation. It is deliberately **required and keyword-only, with no
    default**: this resolver silently degrades to Python rows whenever a
    declaration shape is unsupported, and a default would let a future
    construction site be added unlabeled, which is exactly the invisibility the
    field exists to remove. mypy rejects a site that forgets it.

    ``strategy`` is telemetry, not identity: ``compute_input_fingerprint`` reads
    named fields rather than reflecting over the dataclass, so adding it here
    does not perturb any cached result.
    """

    data: Any
    relationships: list[Any] = field(default_factory=list)
    weights: dict[Any, float | None] = field(default_factory=dict)
    weight_multipliers: dict[Any, float | None] = field(default_factory=dict)
    upstream_result_set: Any | None = None
    database_digests: dict[str, str] = field(default_factory=dict)
    strategy: InputStrategy = field(kw_only=True)


@dataclass(frozen=True, slots=True)
class _ValueRow:
    """A value of a result that stores no rows, in the shape the grouping paths read.

    Deliberately NOT an ``IndicatorResultRow``: an intermediate and a grid layer
    keep values, not the quality flags, confidence or lineage the storage row
    carries, and a full-looking row with those fields silently blanked is how a
    consumer ends up branching on a ``quality_flag`` that was never asked for.
    Two attributes, so a kernel that needs more fails loudly at the attribute it
    wanted rather than quietly reading a default.
    """

    feature_id: Any
    value_numeric: float | None


def _value_rows(values: Mapping[Any, float | None]) -> list[_ValueRow]:
    return [_ValueRow(feature_id, value) for feature_id, value in values.items()]


def _parent_index(relationships: list[Any]) -> tuple[list[Any], dict[Any, int]]:
    """Each containment parent once, and each child's position in that list.

    A child with several edges keeps its last, as the ``{child: parent}`` dict
    built from the same rows does."""
    parents: list[Any] = []
    position: dict[Any, int] = {}
    parent_of_child: dict[Any, int] = {}
    for rel in relationships:
        index = position.get(rel.parent_feature_id)
        if index is None:
            index = position[rel.parent_feature_id] = len(parents)
            parents.append(rel.parent_feature_id)
        parent_of_child[rel.child_feature_id] = index
    return parents, parent_of_child


def _parent_index_of(
    parent_by_child: Mapping[Any, Any],
) -> tuple[list[Any], dict[Any, int]]:
    """``_parent_index`` of a ``{child: parent}`` map."""
    parents: list[Any] = []
    position: dict[Any, int] = {}
    parent_of_child: dict[Any, int] = {}
    for child, parent in parent_by_child.items():
        index = position.get(parent)
        if index is None:
            index = position[parent] = len(parents)
            parents.append(parent)
        parent_of_child[child] = index
    return parents, parent_of_child


def _members(relationships: list[Any]) -> dict[Any, list[Any]]:
    """Each containment parent's children, a child under its last edge only."""
    parents, parent_of_child = _parent_index(relationships)
    members: dict[Any, list[Any]] = {parent: [] for parent in parents}
    for child, index in parent_of_child.items():
        members[parents[index]].append(child)
    return members


def grouped_mean_of_values(
    values: Mapping[Any, float | None],
    parents: list[Any],
    parent_of_child: Mapping[Any, int],
) -> dict[Any, float]:
    """``{parent: mean}`` of a result's values over their parents: ``math.fsum`` of each
    parent's finite values over their count, as ``aggregate_by_parent`` computes it, so
    the two agree bit for bit. A child without a parent is dropped, and parents come out
    in the order their first child appears."""
    import numpy as np

    codes = np.fromiter(
        map(parent_of_child.get, values, repeat(-1)),
        dtype=np.int64,
        count=len(values),
    )
    numbers = np.array(list(values.values()), dtype=np.float64)  # None -> NaN
    contained = np.flatnonzero(codes >= 0)
    usable = contained[np.isfinite(numbers[contained])]
    if not usable.size:
        return {}
    first_codes, first_at = np.unique(codes[contained], return_index=True)
    order = usable[np.argsort(codes[usable], kind="stable")]
    grouped = codes[order]
    starts = np.flatnonzero(np.r_[True, grouped[1:] != grouped[:-1]])
    ends = np.r_[starts[1:], order.size]
    ordered = numbers[order].tolist()
    means = {
        code: math.fsum(ordered[start:end]) / (end - start)
        for code, start, end in zip(
            grouped[starts].tolist(), starts.tolist(), ends.tolist(), strict=True
        )
    }
    return {
        parents[code]: means[code]
        for code in first_codes[np.argsort(first_at)].tolist()
        if code in means
    }


def point_features_of(
    rows: list[Any], attribute_keys: tuple[str, ...]
) -> PointFeatures:
    """``PointFeatures`` of feature rows (scenario-overlaid), holding what the
    repository's point read would: each attribute as its JSON value's text."""
    import json

    import numpy as np
    import shapely

    def text(attributes: dict[str, Any], key: str) -> str | None:
        if key not in attributes:
            return None
        value = attributes[key]
        return value if isinstance(value, str) else json.dumps(value)

    points = shapely.from_wkb([row.geometry_wkb_hex for row in rows])
    return PointFeatures(
        ids=[row.id for row in rows],
        ingestion_run_ids=[row.ingestion_run_id for row in rows],
        x=np.asarray(shapely.get_x(points), dtype=np.float64),
        y=np.asarray(shapely.get_y(points), dtype=np.float64),
        attributes={
            key: [text(row.attributes_json or {}, key) for row in rows]
            for key in attribute_keys
        },
    )


def _empty_ir_container(input_obj: IndicatorResultInput) -> Any:
    """Empty data in the shape the kernel expects for an ``IndicatorResultInput``
    whose optional (``required=False``) dependency never ran.

    Mirrors the populated shapes below: a ``dict`` for the per-feature values
    projection and the grouped/aggregated paths, a ``list`` for the plain
    materialised-row path. So a kernel that does ``inputs[alias].items()`` or
    iterates rows sees an empty-but-correct container instead of ``KeyError``.
    """
    if (
        input_obj.projection in ("values", "values_with_nulls")
        or input_obj.aggregation is not None
        or input_obj.grouped_by is not None
    ):
        return {}
    return []


def consumed_weight_aliases(spec: IndicatorSpec) -> set[str]:
    """Aliases the worker must not resolve as standalone inputs.

    Slice 3: when an IndicatorResultInput declares
    aggregation='weighted_mean' + weight_input=<alias>, the sibling
    ObservationInput is consumed BY the weighted-mean aggregation, so the worker
    must not resolve it as a standalone input — it would land a result the kernel
    doesn't expect. The skip is unconditional (the kernel never
    reads the weight alias). The reuse key skips the same aliases (they
    contribute through the owning input), so both read this one rule.
    """
    skip: set[str] = set()
    for input_obj in spec.inputs.values():
        if (
            isinstance(input_obj, IndicatorResultInput)
            and input_obj.aggregation == "weighted_mean"
        ):
            if input_obj.weight_input is not None:
                skip.add(input_obj.weight_input)
            # The coverage multiplier is consumed by the aggregation too, so the
            # kernel must not be handed it either. Its identity rides on the owning
            # input instead — see ``_ResolvedInput``.
            if input_obj.weight_multiplier_input is not None:
                skip.add(input_obj.weight_multiplier_input)
    return skip


def bound_upstream_result_set(
    backend: Any,
    slug: str,
    *,
    upstream_result_sets: Mapping[str, IndicatorResultSetId] | None,
    scenario_id: ScenarioId | None,
    network_mode: str | None,
) -> Any:
    """The upstream result set a consumer reads, or ``None`` when absent.

    ``upstream_result_sets`` is the dispatcher's map of the sets that succeeded
    in THIS run (computed, reused or re-adopted on resume). A consumer binds to
    those and only those: a slug missing from the map was not dispatched in this
    run and counts as absent, as a disabled one does. The newest succeeded set
    is not a substitute — after a failed run it can be one that was never
    published, so the consumer would be computed from, and keyed on, an
    upstream other than the one published beside it.

    ``None`` (a direct worker call outside a dispatched phase) keeps the newest
    succeeded set. The resolver and the reuse key both read this one rule.
    """
    if upstream_result_sets is None:
        return backend.indicator_result.find_latest_succeeded_result_set(
            indicator_slug=slug, scenario_id=scenario_id, network_mode=network_mode
        )
    result_set_id = upstream_result_sets.get(slug)
    if result_set_id is None:
        return None
    return backend.indicator_result.get_result_set(result_set_id)


def _keeps_null_weights(policy: MethodologyPolicy | None) -> bool:
    """Whether a cell with no value still counts in a weighted mean's denominator
    (legacy GHSCI's ``pop_est.sum()``), by the run's methodology."""
    return policy is not None and policy.regional_mean_missing_cells == "count_weight"


@dataclass(frozen=True)
class PopulationWeighting:
    """The members, people, shares and null rule of one population-weighted mean
    (``InputResolver.population_weighting``), in the form
    ``grouped_population_weighted_mean`` takes them."""

    members: dict[Any, list[Any]]
    weights: dict[Any, float | None]
    multipliers: dict[Any, float | None] | None
    """``None`` when no share applies (``population_border_cells="whole"``)."""
    multiplier_key: str | None
    keep_null_weights: bool
    relationships: list[Any]
    weight_key: str
    weight_type: str


class InputResolver:
    """Resolve declared inputs through repository ports. Stateless across calls
    except for the optional run-scoped read cache; the worker owns one per run.

    ``input_cache`` (a ``RunScopedInputCache``) memoizes the canonical reads —
    features, observations, attributes, containment edges, per-result-set
    projections — across the indicators of one phase. Every entry is keyed by
    its full query signature (scenario included), values are immutable
    (tuples / read-only dict proxies), and the current-result-set *lookup* is
    deliberately never cached (result sets are created during the phase).
    ``None`` keeps the resolver fully stateless (direct worker use, tests).

    ``ephemeral_results`` (a ``RunScopedEphemeralResults``) holds the values of
    compute-intermediate result sets, which have no rows on disk to read. When
    an upstream is one of those, every projection below is served from that
    store instead of the repository — see ``_ephemeral.py``."""

    def __init__(
        self,
        project_backend: Any,
        registry: IndicatorRegistry,
        *,
        input_cache: Any | None = None,
        ephemeral_results: RunScopedEphemeralResults | None = None,
    ) -> None:
        self._backend = project_backend
        self._registry = registry
        self._cache = input_cache
        self._ephemeral = ephemeral_results

    def _cached[T](self, key: tuple[Any, ...], load: Callable[[], T]) -> T:
        # Generic rather than ``-> Any``: every caller returns the loader's own
        # type, and ``Any`` silently erased that at each call site.
        if self._cache is None:
            return load()
        result: T = self._cache.get_or_load(key, load)
        return result

    def resolve(
        self,
        spec: IndicatorSpec,
        *,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
        unavailable_upstreams: set[str] | None = None,
        policy: MethodologyPolicy | None = None,
        upstream_result_sets: Mapping[str, IndicatorResultSetId] | None = None,
    ) -> dict[str, _ResolvedInput]:
        """Resolve every declared input through the project backend's repository
        ports.

        Returns a dict keyed by alias. For non-grouped inputs the
        ``_ResolvedInput.data`` is a flat ``list[Row]``. For ``grouped_by``
        inputs the worker walks ``feature_relationship`` (direct parent lookup,
        depth=1) and ``data`` becomes ``dict[parent_feature_id, list[Row]]``.
        Sidecar fields capture the relationship rows + upstream result_set so the
        fingerprint reflects them.

        ``unavailable_upstreams`` is the run-scoped consistency invariant: slugs
        whose result_sets must NOT be served this run — indicators the project
        disabled plus indicators that failed/skipped earlier in the same run.
        This is the single compute-path consumption point for upstream results,
        so enforcing it here holds for any dispatcher (sequential, the future
        parallel pool, direct worker calls). An unavailable *optional* dependency
        resolves to the same empty fallback container as a never-ran one; an
        unavailable *required* dependency raises (the planner/skip-cascade should
        have prevented scheduling — consuming a frozen prior result would
        silently mix data epochs).

        ``policy`` is the run's methodology. The one thing it changes here is how a
        ``weighted_mean`` weighs its cells (``population_border_cells``,
        ``regional_mean_missing_cells``); ``None`` is the default methodology.

        ``upstream_result_sets``: this run's succeeded sets by slug, the only
        ones an upstream input binds to (``bound_upstream_result_set``).
        """
        unavailable = unavailable_upstreams or set()
        weight_alias_skip = consumed_weight_aliases(spec)

        out: dict[str, _ResolvedInput] = {}
        for alias, input_obj in spec.inputs.items():
            if alias in weight_alias_skip:
                continue
            if isinstance(input_obj, FeatureInput):
                out[alias] = self._resolve_feature(spec, alias, input_obj, scenario_id)
            elif isinstance(input_obj, FeatureAttributeInput):
                out[alias] = self._resolve_feature_attribute(
                    spec, alias, input_obj, scenario_id
                )
            elif isinstance(input_obj, ObservationInput):
                out[alias] = self._resolve_observation(
                    spec, alias, input_obj, scenario_id
                )
            elif isinstance(input_obj, IndicatorResultInput):
                out[alias] = self._resolve_indicator_result(
                    spec,
                    alias,
                    input_obj,
                    scenario_id=scenario_id,
                    network_mode=network_mode,
                    unavailable=unavailable,
                    policy=policy,
                    upstream_result_sets=upstream_result_sets,
                )
            else:
                raise IndicatorWorkerError(
                    f"input {alias!r} on indicator {spec.slug!r} has "
                    f"input_kind={input_obj.input_kind!r} which the worker "
                    "does not resolve"
                )
        self._record_execution_class(spec, out, scenario_id)
        return out

    def _record_execution_class(
        self,
        spec: IndicatorSpec,
        resolved: dict[str, _ResolvedInput],
        scenario_id: ScenarioId | None,
    ) -> None:
        """Publish what this resolution physically did.

        This is the one place all four input kinds converge with their labels, so
        it is the only honest attach point: the class is derived from the
        RESOLVED plan, not from the declaration. A grouped aggregate that
        silently fell back to materialising rows reports
        ``relational_rollup.mean.python`` here and trips
        ``execution_class_mismatch`` — previously it looked identical to a
        pushdown and every test still passed.

        Scenario runs are exempt from the mismatch signal, not from the class:
        the scenario overlay rewrites rows in Python by design, so every
        scenario apply would otherwise raise 26 false alarms for degradation
        that is unavoidable rather than accidental. So is the mean of an
        intermediate (``ephemeral_rollup``): it has no rows for SQL to aggregate.
        """
        recorder = current_task_performance()
        if recorder is None:
            return
        strategies = {alias: item.strategy for alias, item in resolved.items()}
        for strategy in strategies.values():
            recorder.increment(f"input_strategy_{strategy}")
        observed = observed_execution_class(spec, strategies)
        recorder.increment(f"execution_class_{execution_class_counter_name(observed)}")
        if scenario_id is not None or "ephemeral_rollup" in strategies.values():
            return
        declared = execution_class_for_spec(spec)
        if observed != declared:
            recorder.increment("execution_class_mismatch")
            _log.warning(
                "indicator %r resolved as execution_class=%r but its declaration "
                "implies %r: a pushdown degraded to Python materialisation",
                spec.slug,
                observed,
                declared,
            )

    # ---- per-input-kind resolution -----------------------------------

    def _resolve_feature(
        self,
        spec: IndicatorSpec,
        alias: str,
        input_obj: FeatureInput,
        scenario_id: ScenarioId | None,
    ) -> _ResolvedInput:
        """Spatial objects of one feature type (scenario-overlaid)."""
        if input_obj.projection == "ids":
            if scenario_id is None:
                ids = self._cached(
                    ("feature_ids", input_obj.feature_type_slug, "None"),
                    lambda: self._backend.feature.list_current_feature_ids(
                        feature_type_slug=input_obj.feature_type_slug
                    ),
                )
                digest = self._feature_digest(input_obj.feature_type_slug)
                strategy: InputStrategy = "feature_ids_pushdown"
            else:
                full_rows = self._current_features(
                    input_obj.feature_type_slug, scenario_id
                )
                ids = [row.id for row in full_rows]
                digest = self._projected_lineage_digest(full_rows)
                strategy = "feature_ids_materialized"
            digests = {"features": digest}
            return _ResolvedInput(data=ids, database_digests=digests, strategy=strategy)
        if input_obj.projection == "points":
            keys = input_obj.attribute_keys
            if scenario_id is None:
                points = self._cached(
                    ("point_features", input_obj.feature_type_slug, keys),
                    lambda: self._backend.feature.list_current_point_features(
                        feature_type_slug=input_obj.feature_type_slug,
                        attribute_keys=keys,
                    ),
                )
                digest = self._feature_digest(input_obj.feature_type_slug)
                strategy = "feature_points_pushdown"
            else:
                full_rows = self._current_features(
                    input_obj.feature_type_slug, scenario_id
                )
                points = point_features_of(full_rows, keys)
                digest = self._projected_lineage_digest(full_rows)
                strategy = "feature_points_materialized"
            return _ResolvedInput(
                data=points, database_digests={"features": digest}, strategy=strategy
            )
        if input_obj.projection == "spatial":
            if scenario_id is None:
                rows = self._cached(
                    ("spatial_features", input_obj.feature_type_slug, "None"),
                    lambda: self._backend.feature.list_current_spatial_features(
                        feature_type_slug=input_obj.feature_type_slug
                    ),
                )
                digest = self._feature_digest(input_obj.feature_type_slug)
                strategy = "feature_spatial_pushdown"
            else:
                full_rows = self._current_features(
                    input_obj.feature_type_slug, scenario_id
                )
                rows = [
                    SpatialFeature(
                        id=row.id,
                        ingestion_run_id=row.ingestion_run_id,
                        type_slug=row.type_slug,
                        geometry_wkb_hex=row.geometry_wkb_hex,
                        attributes_json=row.attributes_json,
                    )
                    for row in full_rows
                ]
                digest = self._projected_lineage_digest(full_rows)
                strategy = "feature_spatial_materialized"
            digests = {"features": digest}
            return _ResolvedInput(
                data=rows, database_digests=digests, strategy=strategy
            )
        if input_obj.aggregation == "parent":
            return self._feature_parents(spec, alias, input_obj, scenario_id)
        if input_obj.aggregation == "count":
            assert input_obj.grouped_by is not None
            self._validate_direct_grouping(
                alias=alias,
                indicator_slug=spec.slug,
                child_type_slug=input_obj.feature_type_slug,
                parent_type_slug=input_obj.grouped_by,
            )
            if scenario_id is not None:
                return self._scenario_feature_counts(input_obj, scenario_id)
            counts = self._cached(
                (
                    "feature_child_counts",
                    input_obj.feature_type_slug,
                    input_obj.grouped_by,
                ),
                lambda: (
                    self._backend.feature_relationship.count_current_children_by_parent(
                        relationship_kind="spatial_containment",
                        child_type_slug=input_obj.feature_type_slug,
                        parent_type_slug=input_obj.grouped_by,
                    )
                ),
            )
            return _ResolvedInput(
                data=counts,
                strategy="feature_count_pushdown",
                database_digests={
                    "features": self._feature_digest(input_obj.feature_type_slug),
                    "relationships": self._relationship_digest(
                        input_obj.feature_type_slug
                    ),
                    "parents": self._feature_digest(input_obj.grouped_by),
                },
            )
        rows = self._current_features(input_obj.feature_type_slug, scenario_id)
        return self._grouped_or_flat(
            rows,
            spec=spec,
            alias=alias,
            input_obj=input_obj,
            child_type_slug=input_obj.feature_type_slug,
            upstream_rs=None,
            scenario_id=scenario_id,
            kind="feature",
        )

    def _feature_parents(
        self,
        spec: IndicatorSpec,
        alias: str,
        input_obj: FeatureInput,
        scenario_id: ScenarioId | None,
    ) -> _ResolvedInput:
        """``dict[child, parent]``: each child's containment edge to its parent of
        ``grouped_by``. The baseline reads the same predicate the count pushdown
        does (``current_parent_by_child``); a scenario intersects its overlaid
        children with its overlaid edges, as ``_scenario_feature_counts`` does."""
        child, parent = input_obj.feature_type_slug, input_obj.grouped_by
        assert parent is not None
        self._validate_direct_grouping(
            alias=alias,
            indicator_slug=spec.slug,
            child_type_slug=child,
            parent_type_slug=parent,
        )
        if scenario_id is None:
            parents = self._cached(
                ("feature_parents", child, parent),
                lambda: self._backend.feature_relationship.current_parent_by_child(
                    relationship_kind="spatial_containment",
                    child_type_slug=child,
                    parent_type_slug=parent,
                ),
            )
            return _ResolvedInput(
                data=parents,
                strategy="feature_parent_pushdown",
                database_digests={
                    "features": self._feature_digest(child),
                    "relationships": self._relationship_digest(child),
                    "parents": self._feature_digest(parent),
                },
            )
        rows = self._current_features(child, scenario_id)
        grouped, relationships = self._group_rows_by_parent(
            rows,
            child_type_slug=child,
            parent_type_slug=parent,
            scenario_id=scenario_id,
        )
        found: dict[Any, Any] = {}
        for parent_id in sorted(grouped):  # the lowest parent wins, as the baseline
            for row in grouped[parent_id]:
                found.setdefault(row.id, parent_id)
        return _ResolvedInput(
            data=found, relationships=relationships, strategy="feature_parent_python"
        )

    def _scenario_feature_counts(
        self, input_obj: FeatureInput, scenario_id: ScenarioId
    ) -> _ResolvedInput:
        """``dict[parent_feature_id, int]`` under a scenario — the Python twin of
        the count pushdown, mirroring ``rollup_python`` for ``IndicatorResultInput``.

        The SQL count is baseline-only (``r.scenario_id IS NULL`` plus
        ``is_current`` joins on both endpoints), so it cannot see an overlay. Reading
        it under a scenario would answer the wrong question; falling through to
        ``_grouped_or_flat`` instead — which ignores ``aggregation`` — handed the
        kernel ``dict[parent, list[FeatureRow]]`` where it does arithmetic on a
        number.

        The count must reflect the *effective post-overlay* set, and the feature and
        relationship overlays are independent: a ``feature_remove`` does not delete
        that child's containment edges, and a ``feature_add`` is only contained if a
        ``relationship_add`` places it. So counting edges would keep counting a
        removed child and miss an added one. Counting the grouped rows instead
        intersects the overlaid children with the overlaid edges (themselves already
        filtered to current parents of the requested type by
        ``_relationships_for_grouping``) — exactly the three-way join the baseline
        SQL performs. Parents with no child are absent from both, as documented on
        ``count_current_children_by_parent``; the kernel supplies the zero.

        No ``database_digests``: the repository digests are baseline-only for the
        same reason the count is, and a non-empty digest map short-circuits the
        fingerprint past everything else. The counts are fingerprinted as values
        instead, with the relationship lineage on the sidecar as on every other
        grouped path.
        """
        assert input_obj.grouped_by is not None
        rows = self._current_features(input_obj.feature_type_slug, scenario_id)
        grouped, relationships = self._group_rows_by_parent(
            rows,
            child_type_slug=input_obj.feature_type_slug,
            parent_type_slug=input_obj.grouped_by,
            scenario_id=scenario_id,
        )
        return _ResolvedInput(
            data={parent: len(children) for parent, children in grouped.items()},
            relationships=relationships,
            strategy="feature_count_python",
        )

    def _feature_digest(self, feature_type_slug: str) -> str:
        digest: str = self._cached(
            ("digest_features", feature_type_slug),
            lambda: self._backend.feature.digest_current_features(
                feature_type_slug=feature_type_slug
            ),
        )
        return digest

    def _rollup_digests(
        self, upstream_rs: Any, child_type_slug: str, parent_type_slug: str
    ) -> dict[str, str]:
        """Identity of a grouped rollup without its high-cardinality rows: the
        upstream set's values digest, and the current containment and parents
        as the repository's maintained digests."""
        return {
            "upstream_result_set": upstream_identity(upstream_rs),
            "relationships": self._relationship_digest(child_type_slug),
            "parents": self._feature_digest(parent_type_slug),
        }

    def _relationship_digest(self, child_type_slug: str) -> str:
        digest: str = self._cached(
            ("digest_rels", child_type_slug),
            lambda: (
                self._backend.feature_relationship.digest_current_relationship_lineage(
                    relationship_kind="spatial_containment",
                    child_type_slug=child_type_slug,
                )
            ),
        )
        return digest

    @staticmethod
    def _projected_lineage_digest(rows: Any) -> str:
        """Fingerprint a scenario-overlaid projection before dropping wide rows."""
        return canonical_digest(
            sorted((str(row.id), str(row.ingestion_run_id)) for row in rows)
        )

    def _resolve_observation(
        self,
        spec: IndicatorSpec,
        alias: str,
        input_obj: ObservationInput,
        scenario_id: ScenarioId | None,
    ) -> _ResolvedInput:
        """Measured/derived attribute values about features."""
        if input_obj.feature_type_slug is None:
            raise IndicatorWorkerError(
                f"ObservationInput {alias!r} on indicator "
                f"{spec.slug!r} requires feature_type_slug"
            )
        if input_obj.feature_type_slug == "grid_cell":
            return self._resolve_grid_layer(input_obj, scenario_id)
        # Projection pushdown (Slice 9): when the input only needs scalar
        # values, skip Pydantic row materialization and read
        # (feature_id, value_numeric) directly. Kernel sees a dict
        # instead of a list of rows. Incompatible with grouped_by
        # (rejected at authoring by the IDL validator).
        if (
            input_obj.projection in ("values", "values_with_nulls")
            and input_obj.grouped_by is None
        ):
            values = self._observed_values(
                input_obj.attribute_key,
                input_obj.feature_type_slug,
                scenario_id,
                include_nulls=input_obj.projection == "values_with_nulls",
            )
            return _ResolvedInput(data=values, strategy="observation_values_pushdown")
        rows = self._cached(
            (
                "obs_rows",
                input_obj.attribute_key,
                input_obj.feature_type_slug,
                str(scenario_id),
            ),
            lambda: self._backend.observation.list_current_observations(
                attribute_key=input_obj.attribute_key,
                feature_type_slug=input_obj.feature_type_slug,
                scenario_id=scenario_id,
            ),
        )
        return self._grouped_or_flat(
            rows,
            spec=spec,
            alias=alias,
            input_obj=input_obj,
            child_type_slug=input_obj.feature_type_slug,
            upstream_rs=None,
            scenario_id=scenario_id,
            kind="observation",
        )

    def _resolve_grid_layer(
        self, input_obj: ObservationInput, scenario_id: ScenarioId | None
    ) -> _ResolvedInput:
        """The values of a layer on the grid, by feature id. Raises
        ``GridLayerUnavailable`` when it is not stored, unless the input is optional,
        and for what a layer cannot give: rows."""
        key = input_obj.attribute_key
        if input_obj.projection is None:
            raise GridLayerUnavailable(
                f"the grid layer {key!r} gives its values only: no rows and no grouping",
                context={"attribute_key": key},
            )
        # Under the key ``_reuse_key`` reads it by.
        digest = self._cached(
            ("digest_grid_layer", key), lambda: self._backend.grid_layers.digest(key)
        )
        if digest is None and not input_obj.required:
            return _ResolvedInput(data={}, strategy="observation_values_pushdown")
        values = self._observed_values(
            key,
            "grid_cell",
            scenario_id,
            include_nulls=input_obj.projection == "values_with_nulls",
        )
        return _ResolvedInput(
            data=values,
            # Names the values; a scenario's overlay is not in it.
            database_digests=(
                {"grid_layer": digest} if digest and scenario_id is None else {}
            ),
            strategy="observation_values_pushdown",
        )

    def _observed_values(
        self,
        attribute_key: str,
        type_slug: str,
        scenario_id: ScenarioId | None,
        *,
        include_nulls: bool,
    ) -> dict[Any, float | None]:
        """The current value of each feature of a type, with a scenario's overlay: from
        its layer on the grid, from the observations elsewhere."""

        def load() -> Any:
            if type_slug != "grid_cell":
                return self._backend.observation.list_current_values(
                    attribute_key=attribute_key,
                    feature_type_slug=type_slug,
                    scenario_id=scenario_id,
                    include_nulls=include_nulls,
                )
            return grid_values(
                self._backend,
                attribute_key,
                scenario_id=scenario_id,
                include_nulls=include_nulls,
            )

        values: dict[Any, float | None] = self._cached(
            ("obs_values", attribute_key, type_slug, str(scenario_id), include_nulls),
            load,
        )
        return values

    def _resolve_indicator_result(
        self,
        spec: IndicatorSpec,
        alias: str,
        input_obj: IndicatorResultInput,
        *,
        scenario_id: ScenarioId | None,
        network_mode: str | None,
        unavailable: set[str],
        policy: MethodologyPolicy | None = None,
        upstream_result_sets: Mapping[str, IndicatorResultSetId] | None = None,
    ) -> _ResolvedInput:
        """Another indicator's succeeded result_set of this run (composites)."""
        if input_obj.dependency_indicator_slug in unavailable:
            if not input_obj.required:
                # Same fallback shape as a never-ran optional dependency
                # — the kernel's absent-input path, never the frozen
                # prior result_set.
                return _ResolvedInput(
                    data=_empty_ir_container(input_obj), strategy="upstream_empty"
                )
            raise IndicatorWorkerError(
                f"IndicatorResultInput {alias!r} on indicator "
                f"{spec.slug!r}: dependency "
                f"{input_obj.dependency_indicator_slug!r} is unavailable "
                "this run (disabled or failed upstream); refusing to "
                "serve its prior result_set (stale-epoch guard)"
            )
        upstream_rs = bound_upstream_result_set(
            self._backend,
            input_obj.dependency_indicator_slug,
            upstream_result_sets=upstream_result_sets,
            scenario_id=scenario_id,
            network_mode=network_mode,
        )
        if upstream_rs is None:
            if not input_obj.required:
                # Optional dependency with no set in this run (e.g. the GTFS
                # access score in a no-GTFS project). Deliver an empty container
                # in the shape the kernel expects so it can fall back
                # (e.g. sp_access_pt_any_score → OSM-only). The planner
                # already cleared this slug to schedule via the same
                # ``required`` flag.
                return _ResolvedInput(
                    data=_empty_ir_container(input_obj), strategy="upstream_empty"
                )
            raise IndicatorWorkerError(
                f"IndicatorResultInput {alias!r} on indicator "
                f"{spec.slug!r}: no succeeded result_set found "
                f"for dependency {input_obj.dependency_indicator_slug!r} "
                f"under scenario {scenario_id}"
            )
        child_type_slug = self._lookup_indicator_result_grain(
            input_obj.dependency_indicator_slug
        )
        # Two ways to know an upstream is rowless, because the first one can be
        # erased. The stored lineage flag is the durable answer and the only one
        # that survives the process — but the row mapper turns a NULL
        # ``lineage_json`` into ``{}`` (``json_of(d["lineage_json"], {})``), so a
        # set whose lineage was lost would read as an ordinary published result
        # and be served as zero rows. The run store is the second: if this run
        # produced or hooked those values, it knows, whatever the ledger says.
        #
        # ``getattr``: the resolver is exercised against hand-built result-set
        # doubles carrying only the fields the path under test reads. A real
        # row always has the attribute, so an absent one means a double — and a
        # double never stands for a compute intermediate.
        kept: Mapping[Any, float | None] | None = None
        if EPHEMERAL_LINEAGE_KEY in (
            getattr(upstream_rs, "lineage_json", None) or {}
        ) or (self._ephemeral is not None and self._ephemeral.has(upstream_rs.id)):
            # A compute intermediate: the set completed successfully but wrote
            # no rows, so every repository projection below would read zero and
            # return a confidently empty container. Serve from the run store.
            # Only the source of the values differs: one aggregation for both.
            kept = self._kept_values(
                alias, input_obj, spec=spec, upstream_rs=upstream_rs
            )
        on_grid = child_type_slug == "grid_cell"

        def all_values() -> Mapping[Any, float | None]:
            if kept is not None:
                return kept
            if on_grid:
                # For one average: the run's cache would hold each result to its end.
                return result_set_values(self._backend, upstream_rs, include_nulls=True)
            return self._result_values(upstream_rs, include_nulls=True)

        if input_obj.aggregation == "weighted_mean":
            return self._weighted_mean(
                all_values(),
                spec=spec,
                alias=alias,
                input_obj=input_obj,
                upstream_rs=upstream_rs,
                child_type_slug=child_type_slug,
                scenario_id=scenario_id,
                policy=policy,
            )
        if input_obj.grouped_by is not None and input_obj.aggregation is not None:
            self._validate_direct_grouping(
                alias=alias,
                indicator_slug=spec.slug,
                child_type_slug=child_type_slug,
                parent_type_slug=input_obj.grouped_by,
            )
            # An intermediate or a result on the grid has no rows to aggregate in SQL;
            # nor can SQL group rows by a scenario's edges.
            if kept is not None or on_grid or scenario_id is not None:
                strategy: InputStrategy = "rollup_python"
                if kept is not None:
                    strategy = "ephemeral_rollup"
                elif on_grid:
                    strategy = "rollup_values"
                return self._mean(
                    all_values(),
                    upstream_rs=upstream_rs,
                    child_type_slug=child_type_slug,
                    parent_type_slug=input_obj.grouped_by,
                    scenario_id=scenario_id,
                    strategy=strategy,
                )
            # SQL pushdown: a single aggregate query, no row materialised.
            agg_map = self._backend.indicator_result.aggregate_by_parent(
                upstream_rs.id,
                parent_type_slug=input_obj.grouped_by,
                agg=input_obj.aggregation,
            )
            # The aggregate query consumes all high-cardinality inputs inside
            # DuckDB. Their transactionally maintained generations encode the
            # same invalidation signals without materialising lineage rows in
            # Python. Missing generations stay safe because repository digest
            # methods fall back to the legacy row digest.
            return _ResolvedInput(
                data=agg_map,
                upstream_result_set=upstream_rs,
                database_digests=self._rollup_digests(
                    upstream_rs, child_type_slug, input_obj.grouped_by
                ),
                strategy="rollup_pushdown",
            )
        # Per-feature values pushdown for non-grouped IR inputs. Slice 10:
        # same Pydantic-skip pattern as Slice 9 for ObservationInput.
        # Family-3 composites (4 upstream IR inputs × ~30k rows) saved
        # ~35% wall-clock at medium scale.
        if (
            input_obj.projection in ("values", "values_with_nulls")
            and input_obj.grouped_by is None
            and input_obj.aggregation is None
        ):
            include_nulls = input_obj.projection == "values_with_nulls"
            return _ResolvedInput(
                data=(
                    self._result_values(upstream_rs, include_nulls=include_nulls)
                    if kept is None
                    else {
                        feature_id: value
                        for feature_id, value in kept.items()
                        if include_nulls or value is not None
                    }
                ),
                relationships=[],
                upstream_result_set=upstream_rs,
                strategy=(
                    "result_values_pushdown" if kept is None else "ephemeral_values"
                ),
            )
        rows: list[Any] = (
            _value_rows(all_values())
            if kept is not None or on_grid
            else self._cached(
                ("ir_rows", str(upstream_rs.id)),
                lambda: self._backend.indicator_result.list_results(upstream_rs.id),
            )
        )
        return self._grouped_or_flat(
            rows,
            spec=spec,
            alias=alias,
            input_obj=input_obj,
            child_type_slug=child_type_slug,
            upstream_rs=upstream_rs,
            scenario_id=scenario_id,
            kind="result",
        )

    def _result_values(
        self, upstream_rs: Any, *, include_nulls: bool
    ) -> dict[Any, float | None]:
        # Safe to key by set id alone: a succeeded result_set's values are immutable
        # (only the current-set LOOKUP shifts mid-phase, and that is never cached).
        return self._cached(
            ("ir_values", str(upstream_rs.id), include_nulls),
            lambda: result_set_values(
                self._backend, upstream_rs, include_nulls=include_nulls
            ),
        )

    def _mean(
        self,
        values: Mapping[Any, float | None],
        *,
        upstream_rs: Any,
        child_type_slug: str,
        parent_type_slug: str,
        scenario_id: ScenarioId | None,
        strategy: InputStrategy,
    ) -> _ResolvedInput:
        """``{parent: mean}`` of an upstream's ``values``, over the containment edges
        read once per run."""
        if scenario_id is None:
            # The baseline needs each child's parent and nothing else: the same
            # ``{child: parent}`` read ``_feature_parents`` shares (same edges,
            # same endpoints current), not the four-id lineage of every edge.
            parents, parent_of_child = self._cached(
                ("rels_parent_index", child_type_slug, parent_type_slug, "None"),
                lambda: _parent_index_of(
                    self._cached(
                        ("feature_parents", child_type_slug, parent_type_slug),
                        lambda: (
                            self._backend.feature_relationship.current_parent_by_child(
                                relationship_kind="spatial_containment",
                                child_type_slug=child_type_slug,
                                parent_type_slug=parent_type_slug,
                            )
                        ),
                    )
                ),
            )
        else:
            relationships = self._relationships_for_grouping(
                child_type_slug=child_type_slug,
                parent_type_slug=parent_type_slug,
                scenario_id=scenario_id,
            )
            parents, parent_of_child = self._cached(
                (
                    "rels_parent_index",
                    child_type_slug,
                    parent_type_slug,
                    str(scenario_id),
                ),
                lambda: _parent_index(relationships),
            )
        data = grouped_mean_of_values(values, parents, parent_of_child)
        if scenario_id is None:
            # The SQL rollup's identity terms: the edges grouped here are the
            # current containment those digests cover, so fingerprinting ~1.6M
            # relationship pairs per rollup would add nothing but time.
            return _ResolvedInput(
                data=data,
                upstream_result_set=upstream_rs,
                database_digests=self._rollup_digests(
                    upstream_rs, child_type_slug, parent_type_slug
                ),
                strategy=strategy,
            )
        return _ResolvedInput(
            data=data,
            relationships=relationships,
            upstream_result_set=upstream_rs,
            strategy=strategy,
        )

    def _kept_values(
        self,
        alias: str,
        input_obj: IndicatorResultInput,
        *,
        spec: IndicatorSpec,
        upstream_rs: Any,
    ) -> Mapping[Any, float | None]:
        """The values of an upstream that kept no rows, from the run store."""
        if self._ephemeral is None:
            raise IndicatorWorkerError(
                f"IndicatorResultInput {alias!r} on indicator {spec.slug!r}: "
                f"dependency {input_obj.dependency_indicator_slug!r} produced a "
                "compute-intermediate result_set, but this resolver has no "
                "run-scoped store to read it from"
            )
        return self._ephemeral.values_for(
            upstream_rs.id, slug=input_obj.dependency_indicator_slug
        )

    def _grouped_or_flat(
        self,
        rows: list[Any],
        *,
        spec: IndicatorSpec,
        alias: str,
        input_obj: FeatureInput | ObservationInput | IndicatorResultInput,
        child_type_slug: str,
        upstream_rs: Any | None,
        scenario_id: ScenarioId | None,
        kind: Literal["feature", "observation", "result"],
    ) -> _ResolvedInput:
        """Apply ``grouped_by`` if declared, else return the flat rows.

        ``kind`` names the declared input family purely so the resolved rows can
        be labelled. This method serves all three and cannot tell them apart from
        its own arguments; the caller already knows, and re-deriving it here
        would duplicate a predicate the caller just evaluated.

        Validation of the parent-type contract runs unconditionally so that a
        transitive (cross-grain) request fails loudly even when the upstream
        has zero rows.
        """
        if input_obj.grouped_by is None:
            return _ResolvedInput(
                data=rows,
                relationships=[],
                upstream_result_set=upstream_rs,
                strategy=rows_strategy(kind, grouped=False),
            )
        self._validate_direct_grouping(
            alias=alias,
            indicator_slug=spec.slug,
            child_type_slug=child_type_slug,
            parent_type_slug=input_obj.grouped_by,
        )
        grouped, relationships = self._group_rows_by_parent(
            rows,
            child_type_slug=child_type_slug,
            parent_type_slug=input_obj.grouped_by,
            scenario_id=scenario_id,
        )
        return _ResolvedInput(
            data=grouped,
            relationships=relationships,
            upstream_result_set=upstream_rs,
            strategy=rows_strategy(kind, grouped=True),
        )

    def _weight_source(
        self, spec: IndicatorSpec, alias: str, input_obj: IndicatorResultInput
    ) -> tuple[str, str]:
        """``(attribute_key, feature_type_slug)`` of the sibling
        ``ObservationInput`` behind ``aggregation='weighted_mean'``.

        The single runtime copy of the weight-wiring checks. The decorator
        already enforces this contract at authoring time — these re-checks
        exist so a hand-built spec that bypassed ``@indicator`` fails with a
        worker error instead of an ``AttributeError``.
        """
        if input_obj.weight_input is None:
            raise IndicatorWorkerError(
                f"IndicatorResultInput {alias!r} on {spec.slug!r}: "
                "aggregation='weighted_mean' requires weight_input "
                "pointing at a sibling ObservationInput alias"
            )
        weight_obs = spec.inputs.get(input_obj.weight_input)
        if weight_obs is None or not isinstance(weight_obs, ObservationInput):
            raise IndicatorWorkerError(
                f"IndicatorResultInput {alias!r} on {spec.slug!r}: "
                f"weight_input {input_obj.weight_input!r} must point at "
                "an ObservationInput in the same spec"
            )
        if weight_obs.feature_type_slug is None:
            raise IndicatorWorkerError(
                f"weight_input {input_obj.weight_input!r} requires feature_type_slug"
            )
        return weight_obs.attribute_key, weight_obs.feature_type_slug

    def _multiplier_source(
        self,
        spec: IndicatorSpec,
        alias: str,
        input_obj: IndicatorResultInput,
        *,
        policy: MethodologyPolicy | None = None,
    ) -> str | None:
        """The ``attributes_json`` key of the sibling ``FeatureAttributeInput`` scaling
        the weight, or ``None`` when no multiplier is declared, or when the methodology
        counts a border cell whole (``population_border_cells="whole"``): legacy GHSCI
        weighs a cell by all its people, not by the share inside the region.

        The decorator already enforces this contract at authoring time; the re-check
        exists so a hand-built spec that bypassed ``@indicator`` fails with a worker
        error rather than an ``AttributeError``."""
        if input_obj.weight_multiplier_input is None:
            return None
        if policy is not None and policy.population_border_cells == "whole":
            return None
        multiplier = spec.inputs.get(input_obj.weight_multiplier_input)
        if multiplier is None or not isinstance(multiplier, FeatureAttributeInput):
            raise IndicatorWorkerError(
                f"IndicatorResultInput {alias!r} on {spec.slug!r}: "
                f"weight_multiplier_input {input_obj.weight_multiplier_input!r} must "
                "point at a FeatureAttributeInput in the same spec"
            )
        return multiplier.attribute_key

    def population_weighting(
        self,
        spec: IndicatorSpec,
        alias: str,
        *,
        child_type_slug: str,
        scenario_id: ScenarioId | None,
        policy: MethodologyPolicy | None,
    ) -> PopulationWeighting:
        """What the population-weighted mean of ``spec``'s input ``alias`` weighs by:
        its members (containment edges), people, shares (none when the methodology
        counts a border cell whole) and null rule. Read once per run (``_cached``).

        The one reading of these rules, for the published rollups and the access views
        alike, so a view at the published parameters is the stored figure."""
        input_obj = spec.inputs[alias]
        assert isinstance(input_obj, IndicatorResultInput)
        weight_key, weight_type = self._weight_source(spec, alias, input_obj)
        multiplier_key = self._multiplier_source(spec, alias, input_obj, policy=policy)
        parent_type_slug = input_obj.grouped_by
        assert parent_type_slug is not None  # the decorator's contract
        self._validate_direct_grouping(
            alias=alias,
            indicator_slug=spec.slug,
            child_type_slug=child_type_slug,
            parent_type_slug=parent_type_slug,
        )
        relationships = self._relationships_for_grouping(
            child_type_slug=child_type_slug,
            parent_type_slug=parent_type_slug,
            scenario_id=scenario_id,
        )
        return PopulationWeighting(
            members=self._cached(
                ("members", child_type_slug, parent_type_slug, str(scenario_id)),
                lambda: _members(relationships),
            ),
            weights=self._observed_values(
                weight_key, weight_type, scenario_id, include_nulls=True
            ),
            multipliers=(
                None
                if multiplier_key is None
                else self._feature_attribute_values(
                    weight_type, multiplier_key, scenario_id
                )
            ),
            multiplier_key=multiplier_key,
            keep_null_weights=_keeps_null_weights(policy),
            relationships=relationships,
            weight_key=weight_key,
            weight_type=weight_type,
        )

    def _weighted_mean(
        self,
        values: Mapping[Any, float | None],
        *,
        spec: IndicatorSpec,
        alias: str,
        input_obj: IndicatorResultInput,
        upstream_rs: Any,
        child_type_slug: str,
        scenario_id: ScenarioId | None,
        policy: MethodologyPolicy | None,
    ) -> _ResolvedInput:
        """``{parent: population-weighted mean}`` of an upstream's ``values``, on the
        baseline and under a scenario alike."""
        from ghsci.indicators.builtins._kernels import grouped_population_weighted_mean

        weighting = self.population_weighting(
            spec,
            alias,
            child_type_slug=child_type_slug,
            scenario_id=scenario_id,
            policy=policy,
        )
        weight_key, multiplier_key = weighting.weight_key, weighting.multiplier_key
        weight_type, relationships = weighting.weight_type, weighting.relationships
        weights, multipliers = weighting.weights, weighting.multipliers
        parent_type_slug = input_obj.grouped_by
        assert parent_type_slug is not None
        data = grouped_population_weighted_mean(
            weighting.members,
            values,
            weights,
            multipliers,
            multiplier_attribute_key=multiplier_key or "",
            keep_null_weights=weighting.keep_null_weights,
        )
        if scenario_id is not None:
            return _ResolvedInput(
                data=data,
                relationships=relationships,
                weights=weights,
                weight_multipliers=multipliers or {},
                upstream_result_set=upstream_rs,
                strategy="rollup_weighted",
            )
        digests = self._rollup_digests(upstream_rs, child_type_slug, parent_type_slug)
        weights_digest = self._cached(
            ("digest_weights", weight_key),
            lambda: self._backend.grid_layers.digest(weight_key),
        )
        assert weights_digest is not None  # its values were read above
        digests["weights"] = weights_digest
        if multiplier_key is not None:
            digests["weight_multipliers"] = self._cached(
                ("digest_feat_attr", weight_type, multiplier_key),
                lambda: self._backend.feature.digest_current_feature_attribute(
                    feature_type_slug=weight_type, attribute_key=multiplier_key
                ),
            )
        return _ResolvedInput(
            data=data,
            upstream_result_set=upstream_rs,
            database_digests=digests,
            strategy="rollup_weighted",
        )

    def _lookup_indicator_result_grain(self, slug: str) -> str:
        """Return the ``result_grain`` (which is the child feature_type_slug for
        ``grouped_by`` purposes) of a registered indicator."""
        upstream_kernel = self._registry.get(slug)
        upstream_spec: IndicatorSpec = (
            upstream_kernel.__indicator_spec__  # type: ignore[attr-defined]
        )
        return upstream_spec.result_grain

    def _validate_direct_grouping(
        self,
        *,
        alias: str,
        indicator_slug: str,
        child_type_slug: str,
        parent_type_slug: str,
    ) -> None:
        """Verify the requested ``parent_type_slug`` is the child's declared
        direct parent (``feature_type.parent_type_slug``).

        Transitive grouping is rejected here because no v1 indicator needs it (the
        closure-walk primitive is documented for spec coverage but not yet wired
        into the worker).
        """
        try:
            child_type_row = self._cached(
                ("ftype", child_type_slug),
                lambda: self._backend.feature_type.get_by_slug(child_type_slug),
            )
        except Exception as exc:
            raise IndicatorWorkerError(
                f"input {alias!r} on indicator {indicator_slug!r}: "
                f"grouped_by={parent_type_slug!r} on child type "
                f"{child_type_slug!r}: failed to resolve child "
                f"feature_type: {exc}"
            ) from exc
        if child_type_row.parent_type_slug != parent_type_slug:
            raise IndicatorWorkerError(
                f"input {alias!r} on indicator {indicator_slug!r}: "
                f"grouped_by={parent_type_slug!r} is not the direct "
                f"parent of child type {child_type_slug!r} "
                f"(declared parent is "
                f"{child_type_row.parent_type_slug!r}). Transitive "
                "(closure-walk) grouping is not supported by the "
                "current worker."
            )

    def _resolve_feature_attribute(
        self,
        spec: IndicatorSpec,
        alias: str,
        input_obj: FeatureAttributeInput,
        scenario_id: ScenarioId | None,
    ) -> _ResolvedInput:
        """One scalar attribute per feature, flat or grouped to a parent grain."""
        values = self._feature_attribute_values(
            input_obj.feature_type_slug, input_obj.attribute_key, scenario_id
        )
        if input_obj.grouped_by is None:
            return _ResolvedInput(data=values, strategy="feature_attribute_values")
        self._validate_direct_grouping(
            alias=alias,
            indicator_slug=spec.slug,
            child_type_slug=input_obj.feature_type_slug,
            parent_type_slug=input_obj.grouped_by,
        )
        grouped, relationships = self._group_attribute_by_parent(
            values,
            child_type_slug=input_obj.feature_type_slug,
            parent_type_slug=input_obj.grouped_by,
            scenario_id=scenario_id,
        )
        return _ResolvedInput(
            data=grouped,
            relationships=relationships,
            strategy="feature_attribute_grouped",
        )

    def _group_attribute_by_parent(
        self,
        values: dict[Any, float | None],
        *,
        child_type_slug: str,
        parent_type_slug: str,
        scenario_id: ScenarioId | None,
    ) -> tuple[dict[Any, dict[Any, float | None]], list[Any]]:
        """``dict[parent_id, dict[child_id, value | None]]`` over the *containment set*.

        Driven by the **relationships**, never by ``values``. That inversion is the
        whole point: a kernel that iterates the values it happens to have cannot tell
        the difference between "this cell isn't in the region" and "this cell is in the
        region but its data went missing" — and a scenario's ``observation_remove`` or a
        dropped attribute looks exactly like the former. Iterating the edges means every
        contained child is *present*, and a child whose attribute is absent arrives as
        ``None`` (kept distinct from ``0.0``) for the kernel to reject.

        Reuses ``_relationships_for_grouping``, so the edges are scenario-effective and
        already filtered to parents of the requested type; the same list is handed back
        so the fingerprint reflects exactly the edges that contributed.
        """
        valid_relationships = self._relationships_for_grouping(
            child_type_slug=child_type_slug,
            parent_type_slug=parent_type_slug,
            scenario_id=scenario_id,
        )
        grouped: dict[Any, dict[Any, float | None]] = {}
        for rel in valid_relationships:
            child_id = rel.child_feature_id
            grouped.setdefault(rel.parent_feature_id, {})[child_id] = values.get(
                child_id
            )
        return grouped, valid_relationships

    def _group_rows_by_parent(
        self,
        rows: list[Any],
        *,
        child_type_slug: str,
        parent_type_slug: str,
        scenario_id: ScenarioId | None,
    ) -> tuple[dict[Any, list[Any]], list[Any]]:
        """Direct parent-relationship lookup (depth=1).

        Reads every current ``spatial_containment`` row for the given child type
        and **filters to only those whose ``parent_feature_id`` belongs to a
        feature of the requested ``parent_type_slug``** — defense against
        malformed scenario overlays or loader bugs that emit cross-grain
        containment.

        Returns ``(grouped_dict, relationships_used)`` where
        ``relationships_used`` is the post-filter list (so the fingerprint
        reflects only relationships that actually contributed to grouping).
        Caller must already have validated the direct-parent contract via
        ``_validate_direct_grouping``.
        """
        valid_relationships = self._relationships_for_grouping(
            child_type_slug=child_type_slug,
            parent_type_slug=parent_type_slug,
            scenario_id=scenario_id,
        )

        parent_by_child: dict[Any, Any] = {
            r.child_feature_id: r.parent_feature_id for r in valid_relationships
        }
        grouped: dict[Any, list[Any]] = {}
        for row in rows:
            child_id = self._row_feature_id(row)
            if child_id is None:
                continue
            parent_id = parent_by_child.get(child_id)
            if parent_id is None:
                continue
            grouped.setdefault(parent_id, []).append(row)
        return grouped, valid_relationships

    def _relationships_for_grouping(
        self,
        *,
        child_type_slug: str,
        parent_type_slug: str,
        scenario_id: ScenarioId | None,
    ) -> list[Any]:
        # Whole-derivation memo: the raw containment read (125k rows on
        # Turin) AND the parent-validity filter are identical for every
        # sibling input grouping the same child under the same parent.
        return self._cached(
            ("rels", child_type_slug, parent_type_slug, str(scenario_id)),
            lambda: self._load_relationships_for_grouping(
                child_type_slug=child_type_slug,
                parent_type_slug=parent_type_slug,
                scenario_id=scenario_id,
            ),
        )

    def _load_relationships_for_grouping(
        self,
        *,
        child_type_slug: str,
        parent_type_slug: str,
        scenario_id: ScenarioId | None,
    ) -> list[Any]:
        if scenario_id is None:
            # Baseline: nothing downstream reads more than the fingerprint pair
            # and parent_feature_id, so skip building full RelationshipRows.
            # Same predicate, same rows — projection only.
            relationships: list[Any] = (
                self._backend.feature_relationship.list_relationship_lineage_by_kind(
                    relationship_kind="spatial_containment",
                    child_type_slug=child_type_slug,
                )
            )
        else:
            # Under a scenario the overlay rewrites relationship rows, which
            # needs the full row shape.
            relationships = (
                self._backend.feature_relationship.list_relationships_by_kind(
                    relationship_kind="spatial_containment",
                    child_type_slug=child_type_slug,
                    scenario_id=scenario_id,
                )
            )

        # Defense: drop relationships whose parent is NOT a current feature of the
        # requested type. v1 schema invariants make this case impossible in
        # well-formed data, but a malformed scenario overlay could otherwise leak
        # through silently.
        if scenario_id is None:
            parent_ids: list[Any] = self._cached(
                ("feature_ids", parent_type_slug, "None"),
                lambda: self._backend.feature.list_current_feature_ids(
                    feature_type_slug=parent_type_slug
                ),
            )
        else:
            parent_ids = [
                f.id for f in self._current_features(parent_type_slug, scenario_id)
            ]
        valid_parent_ids = set(parent_ids)
        valid_relationships = [
            r for r in relationships if r.parent_feature_id in valid_parent_ids
        ]
        if relationships and not valid_relationships:
            # Containment edges exist but none point at a current parent feature
            # of the requested type — a malformed scenario overlay would land
            # here and otherwise group zero rows silently. Warn (don't raise: a
            # legitimately-empty parent layer is a valid zero-row case).
            _log.warning(
                "grouped_by resolution found %d %s relationships for child %r "
                "but none reference a current %r parent (scenario_id=%s); "
                "grouping will produce zero rows",
                len(relationships),
                "spatial_containment",
                child_type_slug,
                parent_type_slug,
                scenario_id,
            )
        return valid_relationships

    @staticmethod
    def _row_feature_id(row: Any) -> Any | None:
        """Read the row's ``feature_id`` (Observation / IndicatorResult) or
        ``id`` (Feature). Used by the grouping path."""
        return getattr(row, "feature_id", None) or getattr(row, "id", None)

    # ---- shared cached reads -----------------------------------------

    def _current_features(
        self, feature_type_slug: str, scenario_id: ScenarioId | None
    ) -> Any:
        return self._cached(
            ("features", feature_type_slug, str(scenario_id)),
            lambda: self._backend.feature.list_current_features(
                feature_type_slug=feature_type_slug,
                scenario_id=scenario_id,
            ),
        )

    def _feature_attribute_values(
        self,
        feature_type_slug: str,
        attribute_key: str,
        scenario_id: ScenarioId | None,
    ) -> Any:
        return self._cached(
            ("feat_attr", feature_type_slug, attribute_key, str(scenario_id)),
            lambda: self._backend.feature.list_current_feature_attribute(
                feature_type_slug=feature_type_slug,
                attribute_key=attribute_key,
                scenario_id=scenario_id,
            ),
        )


__all__ = [
    "InputResolver",
    "PopulationWeighting",
    "_ResolvedInput",
    "consumed_weight_aliases",
]
