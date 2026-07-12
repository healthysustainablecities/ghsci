"""Resolve an indicator's declared inputs through the project backend ports.

Extracted from the worker: ``InputResolver.resolve`` maps each declared input
(``FeatureInput`` / ``ObservationInput`` / ``IndicatorResultInput``) to a
``_ResolvedInput`` (the kernel-facing data + the sidecar lineage the fingerprint
needs). Handles the projection pushdowns, the ``grouped_by`` parent-relationship
walk, the SQL-aggregate fast path, and the scenario Python-aggregation path.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, cast

from ghsci.indicators._worker_errors import IndicatorWorkerError
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import (
    FeatureInput,
    IndicatorResultInput,
    ObservationInput,
)
from ghsci.indicators.registry import IndicatorRegistry
from ghsci.storage.ids import ScenarioId

_log = logging.getLogger("ghsci.indicators.input_resolver")


@dataclass(frozen=True)
class _ResolvedInput:
    """Internal worker shape: resolved input rows + sidecar lineage.

    ``data`` is what the kernel sees (a flat ``list[Row]`` for non-grouped
    inputs, or a ``dict[parent_feature_id, list[Row]]`` for ``grouped_by``).

    ``relationships`` carries the relationship rows used to build the grouping;
    included in the fingerprint payload so a scenario that mutates only
    containment forces a recompute.

    ``weight_observations`` carries the weight observation rows behind a
    ``weighted_mean`` aggregation (Family-5 population weighting). The kernel
    never sees them (it receives the pre-aggregated ``dict[parent, float]``), but
    they MUST flow into the fingerprint: the weighted-mean SQL pushdown reads the
    *current* weight observations at compute time, so without their lineage a
    population re-ingest that leaves the upstream result_set + containment
    unchanged would silently reuse a stale weighted result. Symmetric to
    ``relationships`` — an external input to the aggregation that is not the
    upstream result_set.

    ``upstream_result_set`` carries the upstream's result_set row (for
    ``IndicatorResultInput`` only) so its ``id``/``input_fingerprint`` flow into
    the downstream fingerprint.
    """

    data: Any
    relationships: list[Any] = field(default_factory=list)
    weight_observations: list[Any] = field(default_factory=list)
    upstream_result_set: Any | None = None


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


class InputResolver:
    """Resolve declared inputs through repository ports. Stateless across calls;
    the worker owns one per run."""

    def __init__(self, project_backend: Any, registry: IndicatorRegistry) -> None:
        self._backend = project_backend
        self._registry = registry

    def resolve(
        self,
        spec: IndicatorSpec,
        *,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
        unavailable_upstreams: set[str] | None = None,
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
        """
        unavailable = unavailable_upstreams or set()
        # Slice 3: when an IndicatorResultInput declares
        # aggregation='weighted_mean' + weight_input=<alias>, the sibling
        # ObservationInput is consumed BY the weighted-mean aggregation (the SQL
        # pushdown's JOIN when scenario_id is None, or the Python-side
        # aggregation under a scenario). Either way the worker must not resolve
        # it as a standalone input — it would do redundant work and land a result
        # the kernel doesn't expect. The skip is unconditional (the kernel never
        # reads the weight alias).
        weight_alias_skip: set[str] = set()
        for input_obj in spec.inputs.values():
            if (
                isinstance(input_obj, IndicatorResultInput)
                and input_obj.aggregation == "weighted_mean"
                and input_obj.weight_input is not None
            ):
                weight_alias_skip.add(input_obj.weight_input)

        out: dict[str, _ResolvedInput] = {}
        for alias, input_obj in spec.inputs.items():
            if alias in weight_alias_skip:
                continue
            if isinstance(input_obj, FeatureInput):
                rows = self._backend.feature.list_current_features(
                    feature_type_slug=input_obj.feature_type_slug,
                    scenario_id=scenario_id,
                )
                child_type_slug = input_obj.feature_type_slug
                upstream_rs = None
            elif isinstance(input_obj, ObservationInput):
                if input_obj.feature_type_slug is None:
                    raise IndicatorWorkerError(
                        f"ObservationInput {alias!r} on indicator "
                        f"{spec.slug!r} requires feature_type_slug"
                    )
                # Projection pushdown (Slice 9): when the input only needs scalar
                # values, skip Pydantic row materialization and read
                # (feature_id, value_numeric) directly. Kernel sees a dict
                # instead of a list of rows. Incompatible with grouped_by
                # (handled below by the grouping path).
                if (
                    input_obj.projection in ("values", "values_with_nulls")
                    and input_obj.grouped_by is None
                ):
                    values = self._backend.observation.list_current_values(
                        attribute_key=input_obj.attribute_key,
                        feature_type_slug=input_obj.feature_type_slug,
                        scenario_id=scenario_id,
                        include_nulls=input_obj.projection == "values_with_nulls",
                    )
                    out[alias] = _ResolvedInput(data=values)
                    continue
                rows = self._backend.observation.list_current_observations(
                    attribute_key=input_obj.attribute_key,
                    feature_type_slug=input_obj.feature_type_slug,
                    scenario_id=scenario_id,
                )
                child_type_slug = input_obj.feature_type_slug
                upstream_rs = None
            elif isinstance(input_obj, IndicatorResultInput):
                if input_obj.dependency_indicator_slug in unavailable:
                    if not input_obj.required:
                        # Same fallback shape as a never-ran optional dependency
                        # — the kernel's absent-input path, never the frozen
                        # prior result_set.
                        out[alias] = _ResolvedInput(data=_empty_ir_container(input_obj))
                        continue
                    raise IndicatorWorkerError(
                        f"IndicatorResultInput {alias!r} on indicator "
                        f"{spec.slug!r}: dependency "
                        f"{input_obj.dependency_indicator_slug!r} is unavailable "
                        "this run (disabled or failed upstream); refusing to "
                        "serve its prior result_set (stale-epoch guard)"
                    )
                upstream_rs = (
                    self._backend.indicator_result.find_current_succeeded_result_set(
                        indicator_slug=input_obj.dependency_indicator_slug,
                        scenario_id=scenario_id,
                        network_mode=network_mode,
                    )
                )
                if upstream_rs is None:
                    if not input_obj.required:
                        # Optional dependency that never ran (e.g. the GTFS access
                        # score in a no-GTFS project). Deliver an empty container
                        # in the shape the kernel expects so it can fall back
                        # (e.g. sp_access_pt_any_score → OSM-only). The planner
                        # already cleared this slug to schedule via the same
                        # ``required`` flag.
                        out[alias] = _ResolvedInput(data=_empty_ir_container(input_obj))
                        continue
                    raise IndicatorWorkerError(
                        f"IndicatorResultInput {alias!r} on indicator "
                        f"{spec.slug!r}: no succeeded result_set found "
                        f"for dependency {input_obj.dependency_indicator_slug!r} "
                        f"under scenario {scenario_id}"
                    )
                child_type_slug = self._lookup_indicator_result_grain(
                    input_obj.dependency_indicator_slug
                )
                # SQL-pushdown fast path (Slice 2): when the input declares both
                # ``grouped_by`` AND ``aggregation``, skip the full row
                # materialisation and run the aggregate as a single SQL query.
                # The kernel receives ``dict[parent_feature_id, float]`` instead
                # of the ``dict[parent, list[row]]`` it would otherwise see.
                if (
                    input_obj.grouped_by is not None
                    and input_obj.aggregation is not None
                    and scenario_id is None
                ):
                    self._validate_direct_grouping(
                        alias=alias,
                        indicator_slug=spec.slug,
                        child_type_slug=child_type_slug,
                        parent_type_slug=input_obj.grouped_by,
                    )
                    weight_obs_rows: list[Any] = []
                    if input_obj.aggregation == "weighted_mean":
                        # Slice 3: Family 5 weighted mean. The weight comes from a
                        # sibling ObservationInput named via weight_input.
                        if input_obj.weight_input is None:
                            raise IndicatorWorkerError(
                                f"IndicatorResultInput {alias!r} on "
                                f"{spec.slug!r}: aggregation="
                                "'weighted_mean' requires weight_input "
                                "pointing at a sibling ObservationInput alias"
                            )
                        weight_obs = spec.inputs.get(input_obj.weight_input)
                        if weight_obs is None or not isinstance(
                            weight_obs, ObservationInput
                        ):
                            raise IndicatorWorkerError(
                                f"IndicatorResultInput {alias!r} on "
                                f"{spec.slug!r}: weight_input "
                                f"{input_obj.weight_input!r} must point at "
                                "an ObservationInput in the same spec"
                            )
                        if weight_obs.feature_type_slug is None:
                            raise IndicatorWorkerError(
                                f"weight_input {input_obj.weight_input!r} "
                                "requires feature_type_slug"
                            )
                        agg_map = (
                            self._backend.indicator_result.aggregate_weighted_by_parent(
                                upstream_rs.id,
                                parent_type_slug=input_obj.grouped_by,
                                weight_attribute_key=weight_obs.attribute_key,
                                weight_feature_type_slug=weight_obs.feature_type_slug,
                            )
                        )
                        # The pushdown reads the *current* weight observations
                        # inside SQL; capture their lineage so a population
                        # re-ingest (new ingestion_run_id) invalidates this
                        # cache even when the upstream result_set + containment
                        # are unchanged. Kernel never sees these rows.
                        weight_obs_rows = (
                            self._backend.observation.list_current_observations(
                                attribute_key=weight_obs.attribute_key,
                                feature_type_slug=weight_obs.feature_type_slug,
                                scenario_id=scenario_id,
                            )
                        )
                    else:
                        agg_map = self._backend.indicator_result.aggregate_by_parent(
                            upstream_rs.id,
                            parent_type_slug=input_obj.grouped_by,
                            agg=input_obj.aggregation,
                        )
                    relationships = self._relationships_for_grouping(
                        child_type_slug=child_type_slug,
                        parent_type_slug=input_obj.grouped_by,
                        scenario_id=scenario_id,
                    )
                    # The fingerprint contribution for the pushdown path is the
                    # upstream result_set's identity, the effective child→parent
                    # relationship lineage, AND (for weighted_mean) the weight
                    # observation lineage. Without the relationships, a containment
                    # change with unchanged upstream values could reuse a stale
                    # result; without the weight lineage, a weight (population)
                    # change with unchanged upstream values + containment could do
                    # the same.
                    out[alias] = _ResolvedInput(
                        data=agg_map,
                        relationships=relationships,
                        weight_observations=weight_obs_rows,
                        upstream_result_set=upstream_rs,
                    )
                    continue
                # Scenario path (Slice 2 generalisation): the SQL pushdown above
                # is gated on ``scenario_id is None`` because it cannot apply the
                # scenario overlay to the grouping relationships or the weight
                # observations. Under a scenario, materialise the overlaid rows
                # and run the SAME aggregation Python-side so the kernel still
                # receives ``dict[parent, float]`` — the shape Family-4/5 kernels
                # require. Without this their ``float(value)`` crashed on a
                # ``list[row]`` for every scenario apply.
                if (
                    input_obj.grouped_by is not None
                    and input_obj.aggregation is not None
                ):
                    self._validate_direct_grouping(
                        alias=alias,
                        indicator_slug=spec.slug,
                        child_type_slug=child_type_slug,
                        parent_type_slug=input_obj.grouped_by,
                    )
                    value_rows = self._backend.indicator_result.list_results(
                        upstream_rs.id
                    )
                    value_grouped, relationships = self._group_rows_by_parent(
                        value_rows,
                        child_type_slug=child_type_slug,
                        parent_type_slug=input_obj.grouped_by,
                        scenario_id=scenario_id,
                    )
                    agg_data, weight_obs_rows = self._aggregate_grouped_python(
                        spec=spec,
                        alias=alias,
                        input_obj=input_obj,
                        value_grouped=value_grouped,
                        scenario_id=scenario_id,
                    )
                    out[alias] = _ResolvedInput(
                        data=agg_data,
                        relationships=relationships,
                        weight_observations=weight_obs_rows,
                        upstream_result_set=upstream_rs,
                    )
                    continue
                # Per-feature values pushdown for non-grouped IR inputs. Slice 10:
                # same Pydantic-skip pattern as Slice 9 for ObservationInput.
                # Family-3 composites (4 upstream IR inputs × ~30k rows) saved
                # ~35% wall-clock at medium scale.
                if (
                    input_obj.projection in ("values", "values_with_nulls")
                    and input_obj.grouped_by is None
                    and input_obj.aggregation is None
                ):
                    values = self._backend.indicator_result.list_values_for_set(
                        upstream_rs.id,
                        include_nulls=input_obj.projection == "values_with_nulls",
                    )
                    out[alias] = _ResolvedInput(
                        data=values,
                        relationships=[],
                        upstream_result_set=upstream_rs,
                    )
                    continue
                rows = self._backend.indicator_result.list_results(upstream_rs.id)
            else:
                raise IndicatorWorkerError(
                    f"input {alias!r} on indicator {spec.slug!r} has "
                    f"input_kind={input_obj.input_kind!r} which is "
                    "not yet supported by the worker (AssetInput / "
                    "ParameterInput land in a later slice)"
                )

            # Apply grouping if declared. Validation of the parent-type contract
            # runs unconditionally so that a transitive (cross-grain) request
            # fails loudly even when the upstream has zero rows.
            if input_obj.grouped_by is not None:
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
                out[alias] = _ResolvedInput(
                    data=grouped,
                    relationships=relationships,
                    upstream_result_set=upstream_rs,
                )
            else:
                out[alias] = _ResolvedInput(
                    data=rows,
                    relationships=[],
                    upstream_result_set=upstream_rs,
                )
        return out

    def _aggregate_grouped_python(
        self,
        *,
        spec: IndicatorSpec,
        alias: str,
        input_obj: IndicatorResultInput,
        value_grouped: dict[Any, list[Any]],
        scenario_id: ScenarioId | None,
    ) -> tuple[dict[Any, float], list[Any]]:
        """Collapse ``dict[parent, list[row]]`` to ``dict[parent, float]`` for
        the scenario path, reusing the same aggregation kernels the Family-4/5
        indicators are built on so baseline (SQL pushdown) and scenario (Python)
        results stay consistent.

        ``mean`` averages each group; ``weighted_mean`` fetches the sibling
        ``weight_input`` observations (scenario-overlaid), groups them by the same
        parent, and population-weights value by weight aligned on child
        feature_id.

        Returns ``(aggregated, weight_rows)`` — ``weight_rows`` is the
        scenario-overlaid weight observations used (empty for ``mean``) so the
        caller can fold their lineage into the fingerprint, exactly as the
        baseline pushdown path does.
        """
        from ghsci.indicators.builtins._kernels import (
            grouped_mean,
            grouped_population_weighted_mean,
        )

        if input_obj.aggregation == "weighted_mean":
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
                    f"weight_input {input_obj.weight_input!r} requires "
                    "feature_type_slug"
                )
            weight_rows = self._backend.observation.list_current_observations(
                attribute_key=weight_obs.attribute_key,
                feature_type_slug=weight_obs.feature_type_slug,
                scenario_id=scenario_id,
            )
            weight_grouped, _ = self._group_rows_by_parent(
                weight_rows,
                child_type_slug=weight_obs.feature_type_slug,
                parent_type_slug=input_obj.grouped_by,  # type: ignore[arg-type]
                scenario_id=scenario_id,
            )
            return (
                {
                    row.feature_id: cast(float, row.value)
                    for row in grouped_population_weighted_mean(
                        value_grouped, weight_grouped
                    )
                },
                weight_rows,
            )
        # ``mean`` (the only other aggregation Family-4 / Family-2-gc use).
        return (
            {
                row.feature_id: cast(float, row.value)
                for row in grouped_mean(value_grouped)
            },
            [],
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
            child_type_row = self._backend.feature_type.get_by_slug(child_type_slug)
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
        relationships = self._backend.feature_relationship.list_relationships_by_kind(
            relationship_kind="spatial_containment",
            child_type_slug=child_type_slug,
            scenario_id=scenario_id,
        )

        # Defense: drop relationships whose parent is NOT a current feature of the
        # requested type. v1 schema invariants make this case impossible in
        # well-formed data, but a malformed scenario overlay could otherwise leak
        # through silently.
        valid_parent_ids = {
            f.id
            for f in self._backend.feature.list_current_features(
                feature_type_slug=parent_type_slug,
                scenario_id=scenario_id,
            )
        }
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


__all__ = ["InputResolver", "_ResolvedInput"]
