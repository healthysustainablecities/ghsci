"""Indicator worker — imperative shell around the pure kernel core.

Per ``docs/architecture/10_INDICATOR_EXECUTION.md`` "Worker contract"
and "Compute kernel contract":

The worker is the only layer that performs canonical I/O. For one
indicator request it:

1. Resolves typed inputs through repository ports (``FeatureRepository``,
   ``ObservationRepository``, ``IndicatorResultRepository``,
   ``FileAssetRepository``).
2. Computes ``input_fingerprint`` (a hash over the resolved input
   identities + parameters + indicator version).
3. Checks ``IndicatorResultRepository.find_active_result_set`` —
   returns the existing row if a ``running``/``succeeded`` set
   matches the fingerprint (the duplicate-run guard from M4 slice 7).
4. Otherwise opens a new result_set with ``status='running'``,
   invokes the kernel, bulk-writes result rows via the repository's
   value-column-union mapping, and transitions to ``succeeded``.
5. On any exception the result_set transitions to ``failed`` and the
   exception re-raises.

Slice 6 covered the **direct-computation-kind** path end-to-end
(``FeatureInput`` + ``ObservationInput`` only). M10.4a extends
the worker to support every input kind required by Families
3 + 4 + 5 of the indicator catalog:

* ``IndicatorResultInput`` resolution: looks up the most recent
  ``succeeded`` result_set for the dependency slug + scenario via
  ``IndicatorResultRepository.find_current_succeeded_result_set``,
  then reads its rows via ``list_results``. The upstream
  ``result_set_id`` and ``input_fingerprint`` flow into the
  downstream's fingerprint payload — recomputing an upstream
  forces a downstream recompute (no slug-only staleness).
* ``grouped_by`` direct: when an input declares
  ``grouped_by=<parent_feature_type_slug>`` and the child's
  ``feature_type.parent_type_slug`` matches, the worker does a
  single batch read via
  ``FeatureRelationshipRepository.list_relationships_by_kind``
  and groups rows by ``parent_feature_id``. The kernel receives
  ``dict[parent_id, list[row]]`` instead of a flat list.
* Relationship lineage in the fingerprint: for grouped inputs,
  the relationship row identity tuples are part of the
  fingerprint payload, so a scenario overlay that changes only
  containment forces a recompute.

Still deferred:

* ``AssetInput`` / ``ParameterInput`` resolution.
* Transitive (closure-walk) ``grouped_by`` — implemented for
  spec coverage but no v1 indicator uses it.
* Cancellation + OpenLineage emission.
* Materialization triggers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from pydantic import BaseModel

from ghsci._hashing import canonical_digest
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import (
    FeatureInput,
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
    ObservationInput,
)
from ghsci.indicators.registry import IndicatorRegistry
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    IndicatorResultSetId,
    ProjectId,
    ScenarioId,
    TaskId,
)
from ghsci.storage.interfaces.indicator_result import (
    IndicatorResultRow as PersistedIndicatorResultRow,
)
from ghsci.storage.interfaces.observation import ValueType


@dataclass(frozen=True)
class _ResolvedInput:
    """Internal worker shape: resolved input rows + sidecar lineage.

    ``data`` is what the kernel sees (a flat ``list[Row]`` for
    non-grouped inputs, or a ``dict[parent_feature_id, list[Row]]``
    for ``grouped_by``).

    ``relationships`` carries the relationship rows used to build
    the grouping; included in the fingerprint payload so a scenario
    that mutates only containment forces a recompute.

    ``upstream_result_set`` carries the upstream's result_set row
    (for ``IndicatorResultInput`` only) so its
    ``id``/``input_fingerprint`` flow into the downstream
    fingerprint.
    """

    data: Any
    relationships: list[Any] = field(default_factory=list)
    upstream_result_set: Any | None = None


class IndicatorWorkerError(RuntimeError):
    """Worker-level failure (input resolution, kernel exception,
    persistence error). Wraps the originating exception as the
    cause."""

    code = "indicator_worker"


class IndicatorWorker:
    """Single-indicator imperative shell.

    The worker is stateless across invocations — one call resolves
    inputs, runs the kernel, persists results. The planner +
    orchestrator (full apply path; slice 7) own multi-indicator
    scheduling.
    """

    def __init__(
        self,
        *,
        project_backend: Any,
        project_id: ProjectId,
        config_snapshot_id: ConfigSnapshotId,
        registry: IndicatorRegistry,
        scratch_dir: Path,
        code_version: str = "v1",
    ) -> None:
        self._backend = project_backend
        self._project_id = project_id
        self._config_snapshot_id = config_snapshot_id
        self._registry = registry
        self._scratch_dir = scratch_dir
        self._code_version = code_version

    def run_indicator(
        self,
        slug: str,
        *,
        task_id: TaskId | None = None,
        scenario_id: ScenarioId | None = None,
        network_mode: str | None = None,
        parameters_json: dict[str, Any] | None = None,
    ) -> Any:
        """Run a single indicator end-to-end. Returns the
        ``IndicatorResultSetRow`` for the (running or freshly
        completed) result_set.

        If a matching active result_set already exists for
        ``(slug, fingerprint, scenario_id)`` per the duplicate-run
        guard, the existing row is returned without re-running the
        kernel.
        """
        kernel = self._registry.get(slug)
        spec: IndicatorSpec = kernel.__indicator_spec__  # type: ignore[attr-defined]

        params = self._validate_params(spec, parameters_json or {})
        # Persist + fingerprint use the JSON-serialisable form of the
        # params; the kernel receives the typed model instance (or
        # plain dict when spec.parameters_model is None).
        params_json: dict[str, Any] = (
            params.model_dump(mode="json")
            if hasattr(params, "model_dump")
            else dict(params)
        )
        resolved_inputs = self._resolve_inputs(
            spec, scenario_id=scenario_id, network_mode=network_mode
        )
        fingerprint = self._compute_fingerprint(
            spec, params_json, resolved_inputs, scenario_id, network_mode
        )
        params_hash = canonical_digest(params_json)

        # Duplicate-run guard: if a result_set exists for this
        # (slug, fingerprint, scenario_id, network_mode), reuse it instead of
        # re-running the kernel.
        existing = self._backend.indicator_result.find_active_result_set(
            indicator_slug=slug,
            input_fingerprint=fingerprint,
            scenario_id=scenario_id,
            network_mode=network_mode,
        )
        if existing is not None:
            return existing

        # Open the result set.
        rs = self._backend.indicator_result.open_result_set(
            indicator_slug=slug,
            task_id=task_id or TaskId(uuid4()),
            scenario_id=scenario_id,
            network_mode=network_mode,
            config_snapshot_id=self._config_snapshot_id,
            parameters_hash=params_hash,
            parameters_json=params_json,
            input_fingerprint=fingerprint,
            code_version=self._code_version,
        )

        try:
            ctx = self._build_context(spec, rs.id, scenario_id, network_mode)
            kernel_inputs = {
                alias: resolved.data for alias, resolved in resolved_inputs.items()
            }
            kernel_rows = list(kernel(ctx, kernel_inputs, params))
            persisted_rows = self._to_persisted_rows(spec, rs.id, kernel_rows)
            self._backend.indicator_result.write_indicator_results(
                rs.id, persisted_rows
            )
            return self._backend.indicator_result.complete_result_set(
                rs.id,
                status="succeeded",
                completed_at=datetime.now(UTC),
            )
        except Exception:
            self._backend.indicator_result.complete_result_set(
                rs.id,
                status="failed",
                completed_at=datetime.now(UTC),
            )
            raise

    # ---- internals --------------------------------------------------

    def _validate_params(self, spec: IndicatorSpec, raw: dict[str, Any]) -> Any:
        """Validate the raw params against the spec's parameters_model
        (if any) and return the **model instance**, not a dict. Every
        kernel that has a parameters_model accesses params via
        attribute (``params.threshold_m``, ``params.weights``), so
        returning the model preserves type-safety and avoids the
        ``AttributeError: 'dict' has no attribute X`` failure the
        benchmark suite surfaced on Family-1 access scores."""
        if spec.parameters_model is None:
            return dict(raw)
        from pydantic import ValidationError

        try:
            return spec.parameters_model.model_validate(raw)
        except ValidationError as exc:
            raise IndicatorWorkerError(
                f"indicator {spec.slug!r} params failed validation: "
                f"{exc.errors()[0]['msg'] if exc.errors() else 'invalid'}"
            ) from exc

    def _resolve_inputs(
        self,
        spec: IndicatorSpec,
        *,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> dict[str, _ResolvedInput]:
        """Resolve every declared input through the project backend's
        repository ports.

        Returns a dict keyed by alias. For non-grouped inputs the
        ``_ResolvedInput.data`` is a flat ``list[Row]``. For
        ``grouped_by`` inputs the worker walks
        ``feature_relationship`` (direct parent lookup, depth=1)
        and ``data`` becomes ``dict[parent_feature_id, list[Row]]``.
        Sidecar fields capture the relationship rows + upstream
        result_set so the fingerprint reflects them.
        """
        # Slice 3: when an IndicatorResultInput declares
        # aggregation='weighted_mean' + weight_input=<alias>, the
        # sibling ObservationInput is consumed BY the weighted-mean
        # aggregation (the SQL pushdown's JOIN when scenario_id is None,
        # or the Python-side aggregation under a scenario). Either way the
        # worker must not resolve it as a standalone input — it would do
        # redundant work and land a result the kernel doesn't expect. The
        # skip is unconditional (the kernel never reads the weight alias).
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
                # Projection pushdown (Slice 9): when the input only
                # needs scalar values, skip Pydantic row materialization
                # and read (feature_id, value_numeric) directly. Kernel
                # sees a dict instead of a list of rows. Incompatible
                # with grouped_by (handled below by the grouping path).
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
                upstream_rs = (
                    self._backend.indicator_result.find_current_succeeded_result_set(
                        indicator_slug=input_obj.dependency_indicator_slug,
                        scenario_id=scenario_id,
                        network_mode=network_mode,
                    )
                )
                if upstream_rs is None:
                    raise IndicatorWorkerError(
                        f"IndicatorResultInput {alias!r} on indicator "
                        f"{spec.slug!r}: no succeeded result_set found "
                        f"for dependency {input_obj.dependency_indicator_slug!r} "
                        f"under scenario {scenario_id}"
                    )
                child_type_slug = self._lookup_indicator_result_grain(
                    input_obj.dependency_indicator_slug
                )
                # SQL-pushdown fast path (Slice 2): when the input
                # declares both ``grouped_by`` AND ``aggregation``,
                # skip the full row materialisation and run the
                # aggregate as a single SQL query. The kernel receives
                # ``dict[parent_feature_id, float]`` instead of the
                # ``dict[parent, list[row]]`` it would otherwise see.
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
                    if input_obj.aggregation == "weighted_mean":
                        # Slice 3: Family 5 weighted mean. The weight
                        # comes from a sibling ObservationInput named
                        # via weight_input.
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
                    else:
                        agg_map = self._backend.indicator_result.aggregate_by_parent(
                            upstream_rs.id,
                            parent_type_slug=input_obj.grouped_by,
                            agg=input_obj.aggregation,
                        )
                    # The fingerprint contribution for the pushdown
                    # path is the upstream result_set's identity
                    # (carried through _ResolvedInput.upstream_result_set
                    # — same as the materialisation path).
                    out[alias] = _ResolvedInput(
                        data=agg_map,
                        relationships=[],
                        upstream_result_set=upstream_rs,
                    )
                    continue
                # Scenario path (Slice 2 generalisation): the SQL pushdown
                # above is gated on ``scenario_id is None`` because it
                # cannot apply the scenario overlay to the grouping
                # relationships or the weight observations. Under a
                # scenario, materialise the overlaid rows and run the SAME
                # aggregation Python-side so the kernel still receives
                # ``dict[parent, float]`` — the shape Family-4/5 kernels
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
                    out[alias] = _ResolvedInput(
                        data=self._aggregate_grouped_python(
                            spec=spec,
                            alias=alias,
                            input_obj=input_obj,
                            value_grouped=value_grouped,
                            scenario_id=scenario_id,
                        ),
                        relationships=relationships,
                        upstream_result_set=upstream_rs,
                    )
                    continue
                # Per-feature values pushdown for non-grouped IR inputs.
                # Slice 10: same Pydantic-skip pattern as Slice 9 for
                # ObservationInput. Family-3 composites (4 upstream IR
                # inputs × ~30k rows) saved ~35% wall-clock at medium
                # scale.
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

            # Apply grouping if declared. Validation of the
            # parent-type contract runs unconditionally so that a
            # transitive (cross-grain) request fails loudly even
            # when the upstream has zero rows.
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
    ) -> dict[Any, float]:
        """Collapse ``dict[parent, list[row]]`` to ``dict[parent, float]``
        for the scenario path, reusing the same aggregation kernels the
        Family-4/5 indicators are built on so baseline (SQL pushdown) and
        scenario (Python) results stay consistent.

        ``mean`` averages each group; ``weighted_mean`` fetches the
        sibling ``weight_input`` observations (scenario-overlaid), groups
        them by the same parent, and population-weights value by weight
        aligned on child feature_id.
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
            return {
                row.feature_id: cast(float, row.value)
                for row in grouped_population_weighted_mean(
                    value_grouped, weight_grouped
                )
            }
        # ``mean`` (the only other aggregation Family-4 / Family-2-gc use).
        return {
            row.feature_id: cast(float, row.value)
            for row in grouped_mean(value_grouped)
        }

    def _lookup_indicator_result_grain(self, slug: str) -> str:
        """Return the ``result_grain`` (which is the child feature_type_slug
        for ``grouped_by`` purposes) of a registered indicator."""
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
        """Verify the requested ``parent_type_slug`` is the child's
        declared direct parent (``feature_type.parent_type_slug``).

        Transitive grouping is rejected here because no v1 indicator
        needs it (the closure-walk primitive is documented for spec
        coverage but not yet wired into the worker).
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

        Reads every current ``spatial_containment`` row for the given
        child type and **filters to only those whose
        ``parent_feature_id`` belongs to a feature of the requested
        ``parent_type_slug``** — defense against malformed scenario
        overlays or loader bugs that emit cross-grain containment.

        Returns ``(grouped_dict, relationships_used)`` where
        ``relationships_used`` is the post-filter list (so the
        fingerprint reflects only relationships that actually
        contributed to grouping). Caller must already have validated
        the direct-parent contract via
        ``_validate_direct_grouping``.
        """
        relationships = self._backend.feature_relationship.list_relationships_by_kind(
            relationship_kind="spatial_containment",
            child_type_slug=child_type_slug,
            scenario_id=scenario_id,
        )

        # Defense: drop relationships whose parent is NOT a current
        # feature of the requested type. v1 schema invariants make
        # this case impossible in well-formed data, but a malformed
        # scenario overlay could otherwise leak through silently.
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

    @staticmethod
    def _row_feature_id(row: Any) -> Any | None:
        """Read the row's ``feature_id`` (Observation / IndicatorResult)
        or ``id`` (Feature). Used by the grouping path."""
        return getattr(row, "feature_id", None) or getattr(row, "id", None)

    def _compute_fingerprint(
        self,
        spec: IndicatorSpec,
        params: dict[str, Any],
        resolved_inputs: dict[str, _ResolvedInput],
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> str:
        """SHA-256 fingerprint per ``06_CANONICAL_DATA_MODEL.md``
        "input_fingerprint".

        Composition (sorted, canonicalized JSON):

        1. ``slug`` + ``version``
        2. ``scenario_id`` (None for baseline)
        3. ``params`` (sorted-keys JSON)
        4. Per input alias:
           - **rows**: sorted ``(row_id, ingestion_run_id)`` tuples
             of every resolved row.
           - **relationships**: for grouped inputs, sorted
             ``(relationship_id, derived_from_ingestion_run_id)``
             tuples of every relationship row used for grouping —
             so a scenario that mutates only containment forces a
             recompute (per
             ``10_INDICATOR_EXECUTION.md`` §"`grouped_by` resolution"
             step 6).
           - **upstream_result_set**: for ``IndicatorResultInput``,
             the upstream's ``(result_set_id, input_fingerprint)``
             pair — recomputing an upstream produces a new
             result_set whose id (and probably fingerprint)
             differs, so the downstream is automatically
             invalidated.
        """
        payload: dict[str, Any] = {
            "slug": spec.slug,
            "version": spec.version,
            "scenario_id": str(scenario_id) if scenario_id else None,
            # Travel mode is a run dimension: a network-agnostic indicator
            # (e.g. population_per_sqkm) has identical inputs across modes, so
            # without this its fingerprint would collide and the second mode's
            # apply would reuse the first mode's result_set. Folding mode in
            # keeps each mode's results distinct (mirrors scenario_id).
            "network_mode": network_mode,
            "params": params,
            "inputs": {},
        }
        for alias, resolved in resolved_inputs.items():
            entry: dict[str, Any] = {}
            # For ``IndicatorResultInput``, identity is fully covered
            # by ``upstream_result_set: (id, input_fingerprint)`` — the
            # upstream result_set id changes whenever its rows do
            # (recomputing always produces a new id). ``IndicatorResultRow``
            # has no ``id`` / ``ingestion_run_id`` fields, so the per-row
            # enumeration produced sorted lists of ``("", "")`` tuples —
            # noise that paid 88k Pydantic ``__getattr__`` calls per call.
            # Skip it when an upstream result_set is present.
            if resolved.upstream_result_set is not None:
                rs = resolved.upstream_result_set
                entry["upstream_result_set"] = (
                    str(rs.id),
                    rs.input_fingerprint,
                )
            elif (
                isinstance(resolved.data, dict)
                and resolved.data
                and all(
                    v is None or isinstance(v, int | float)
                    for v in resolved.data.values()
                )
            ):
                # Slice 9 (extended): ObservationInput projection — data
                # is ``dict[FeatureId, float | None]``. Identity is the
                # sorted (feature_id, value) items; no row materialization
                # cost. ``None`` (from projection="values_with_nulls")
                # serialises to JSON null — distinct from any numeric
                # value, so the fingerprint correctly differentiates
                # "missing observation" from "value 0.0".
                entry["values"] = sorted(
                    (
                        (str(k), float(v) if v is not None else None)
                        for k, v in resolved.data.items()
                    ),
                    key=lambda t: t[0],
                )
            else:
                row_iter = self._iter_rows_for_fingerprint(resolved.data)
                entry["rows"] = sorted(self._row_lineage_tuple(r) for r in row_iter)
            if resolved.relationships:
                entry["relationships"] = sorted(
                    self._relationship_lineage_tuple(r) for r in resolved.relationships
                )
            payload["inputs"][alias] = entry
        return canonical_digest(payload)

    @staticmethod
    def _iter_rows_for_fingerprint(data: Any) -> Any:
        """Flatten the kernel-facing input shape so the fingerprint
        sees every row exactly once whether it came in as a flat
        list or a grouped dict.

        Aggregate-pushdown case: when ``data`` is ``dict[parent, float]``
        (from ``IndicatorResultInput(aggregation='mean')``) there are no
        upstream rows materialised; the fingerprint's
        ``upstream_result_set.input_fingerprint`` already covers
        identity for that branch. Yield nothing in that case."""
        if isinstance(data, dict):
            for group_rows in data.values():
                if not isinstance(group_rows, list):
                    # Aggregate pushdown — scalar per parent. Identity
                    # is covered by the upstream result_set fingerprint.
                    return
                yield from group_rows
        else:
            yield from data

    @staticmethod
    def _relationship_lineage_tuple(rel: Any) -> tuple[str, str]:
        """``(relationship_id, derived_from_ingestion_run_id)`` —
        identity tuple for a ``RelationshipRow`` carrying lineage
        for the fingerprint."""
        rid = getattr(rel, "id", None)
        run_id = getattr(rel, "derived_from_ingestion_run_id", None)
        return (
            str(rid) if rid is not None else "",
            str(run_id) if run_id is not None else "",
        )

    def _row_lineage_tuple(self, row: Any) -> tuple[str, str]:
        """``(row_id, ingestion_run_id)`` — the per-row identity
        carrying lineage for the fingerprint. Both fields are
        guaranteed by FeatureRow / ObservationRow."""
        row_id = getattr(row, "id", None)
        ingestion_run_id = getattr(row, "ingestion_run_id", None)
        return (
            str(row_id) if row_id is not None else "",
            str(ingestion_run_id) if ingestion_run_id is not None else "",
        )

    def _build_context(
        self,
        spec: IndicatorSpec,
        result_set_id: IndicatorResultSetId,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
    ) -> IndicatorContext:
        return IndicatorContext(
            project_id=self._project_id,
            task_id=TaskId(uuid4()),
            result_set_id=result_set_id,
            indicator_slug=spec.slug,
            code_version=self._code_version,
            config_snapshot_id=self._config_snapshot_id,
            scenario_id=scenario_id,
            network_mode=network_mode,
            work_dir=self._scratch_dir / spec.slug / "work",
            artifacts_dir=self._scratch_dir / spec.slug / "artifacts",
        )

    def _to_persisted_rows(
        self,
        spec: IndicatorSpec,
        result_set_id: IndicatorResultSetId,
        kernel_rows: list[IndicatorResultRow],
    ) -> list[PersistedIndicatorResultRow]:
        """Translate kernel-shape rows (single ``value`` field) into
        storage-shape rows (value-column-union: numeric / text /
        json) per ``06_CANONICAL_DATA_MODEL.md``
        "Value-column-union invariant"."""
        now = datetime.now(UTC)
        out: list[PersistedIndicatorResultRow] = []
        for row in kernel_rows:
            mapped = _map_value_to_columns(row.value, spec.value_type)
            out.append(
                PersistedIndicatorResultRow(
                    result_set_id=result_set_id,
                    feature_id=FeatureId(row.feature_id),
                    value_type=spec.value_type,
                    value_numeric=mapped["value_numeric"],
                    value_text=mapped["value_text"],
                    value_json=mapped["value_json"],
                    unit=spec.unit,
                    quality_flag=row.quality_flag,
                    confidence=row.confidence,
                    status="ok",
                    lineage_json=dict(row.lineage_json or {}),
                    computed_at=now,
                )
            )
        return out


def _map_value_to_columns(value: Any, value_type: ValueType) -> dict[str, Any]:
    """Map a kernel-yielded ``value`` to the storage-shape
    value-column-union per ``06_CANONICAL_DATA_MODEL.md``.

    Exactly one of ``value_numeric`` / ``value_text`` / ``value_json``
    is populated (the others stay ``None``) — the storage layer's
    Pydantic guard enforces this on construction.
    """
    out: dict[str, Any] = {
        "value_numeric": None,
        "value_text": None,
        "value_json": None,
    }
    if value is None:
        # Caller must have set quality_flag='null'; the storage row
        # validator catches a mismatch.
        return out
    if value_type in {"numeric", "integer"}:
        out["value_numeric"] = float(value)
    elif value_type == "boolean":
        out["value_numeric"] = float(bool(value))  # 0/1 by convention
    elif value_type in {"text", "categorical"}:
        out["value_text"] = str(value)
    elif value_type in {"object", "array"}:
        if isinstance(value, BaseModel):
            out["value_json"] = value.model_dump(mode="json")
        else:
            out["value_json"] = value
    else:  # pragma: no cover — exhaustive on closed enum
        raise IndicatorWorkerError(
            f"unsupported value_type {value_type!r} for kernel result mapping"
        )
    return out


__all__ = ["IndicatorWorker", "IndicatorWorkerError"]
