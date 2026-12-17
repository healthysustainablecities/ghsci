"""Indicator worker — imperative shell around the pure kernel core.

Per ``docs/architecture/10_INDICATOR_EXECUTION.md`` "Worker contract": the
worker is the only layer that performs canonical I/O for one indicator request.
It (1) resolves typed inputs (``InputResolver``), (2) fingerprints them
(``compute_input_fingerprint``), (3) reuses a matching active result_set if one
exists (duplicate-run guard), else (4) opens a new ``running`` result_set,
invokes the kernel, writes its values (a layer for a result on the grid, rows
for any other) and transitions to ``succeeded`` — or to ``failed`` + re-raise on
any exception.

Input resolution, fingerprinting, and result-row mapping live in the
``_input_resolver`` / ``_input_fingerprint`` / ``_result_writer`` collaborators;
this module is the lifecycle shell that composes them. Still deferred:
``AssetInput`` / ``ParameterInput`` resolution; transitive (closure-walk)
grouping; cancellation + OpenLineage emission; materialization triggers.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import numpy as np

from ghsci._abort import IndicatorAbortedError
from ghsci._code_identity import software_versions
from ghsci._hashing import canonical_digest
from ghsci._params import validate_params
from ghsci.indicators._analysed_cells import analysed_cell_ids, restrict_to_cells
from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators._ephemeral import (
    EPHEMERAL_LINEAGE_KEY,
    RunScopedEphemeralResults,
    is_ephemeral_spec,
    persist_sample_grain_override,
)
from ghsci.indicators._input_fingerprint import (
    compute_input_fingerprint,
    indicator_code_version,
)
from ghsci.indicators._input_resolver import InputResolver
from ghsci.indicators._result_writer import (
    auto_columnar_batch,
    batch_rows,
    intermediate_values,
    iter_persisted_rows,
    to_persisted_batch,
)
from ghsci.indicators._reuse_key import compute_reuse_key
from ghsci.indicators._values_digest import VALUES_DIGEST_KEY, result_values_digest
from ghsci.indicators._worker_errors import IndicatorWorkerError
from ghsci.indicators.config import effective_params_json
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import IndicatorContext, IndicatorResultBatch
from ghsci.indicators.methodology import (
    DEFAULT_METHODOLOGY,
    MethodologyPolicy,
    methodology_identity,
    resolve_methodology,
)
from ghsci.indicators.registry import IndicatorRegistry
from ghsci.performance import current_task_performance, task_performance_phase
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FeatureId,
    IndicatorResultSetId,
    ProjectId,
    ScenarioId,
    TaskId,
    new_row_id,
)
from ghsci.storage.interfaces.indicator_result import IndicatorResultSetRow
from ghsci.storage.interfaces.observation import QualityFlag

_log = logging.getLogger("ghsci.indicators.worker")


def _materialize_kernel_output(
    spec: IndicatorSpec, kernel_output: Any
) -> tuple[IndicatorResultBatch | list[Any], str]:
    """Drain a kernel's return into the shape persistence consumes, and say which.

    Draining here (rather than leaving the generator lazy) keeps the kernel body
    out of the write transaction: a lazy iterator would run the whole producer
    inside ``write_results_and_complete``, holding a write transaction for the
    producer's full runtime and serialising indicators that are meant to
    overlap.
    """
    if isinstance(kernel_output, IndicatorResultBatch):
        return kernel_output, "columnar_explicit"
    materialized = list(kernel_output)
    adapted = auto_columnar_batch(spec, materialized)
    return (adapted or materialized), ("columnar_adapted" if adapted else "rows")


def _values_from_kernel_output(
    spec: IndicatorSpec,
    result_set_id: IndicatorResultSetId,
    kernel_rows: IndicatorResultBatch | list[Any],
) -> tuple[dict[FeatureId, float | None], dict[FeatureId, QualityFlag]]:
    """The values of a result that stores no rows, and the flag of each that is not
    ``ok``: a compute intermediate, or a result on the grid, whose values and flags
    are a layer.

    Both branches apply the ``_result_writer`` checks the row path does,
    so the declared-contract checks (numeric shape, finiteness, integrality)
    still raise and the out-of-range warning still fires.
    """
    if spec.value_type not in {"numeric", "integer"}:
        raise IndicatorWorkerError(
            f"indicator {spec.slug!r} reports at the grain {spec.result_grain!r} "
            f"but declares value_type={spec.value_type!r}; only numeric results "
            "can be stored without rows"
        )
    if isinstance(kernel_rows, IndicatorResultBatch):
        persisted = to_persisted_batch(spec, result_set_id, kernel_rows)
        values: list[float | None] = persisted.values.tolist()
        if kernel_rows.nulls is not None:
            values = [
                None if null else value
                for null, value in zip(kernel_rows.nulls, values, strict=True)
            ]
        flag_of = persisted.quality_flags
        if isinstance(flag_of, str):
            flag_of = [flag_of] * len(values)
        result: dict[FeatureId, float | None] = {}
        flags: dict[FeatureId, QualityFlag] = {}
        for feature_id, value, flag in zip(
            persisted.feature_ids, values, flag_of, strict=True
        ):
            fid = FeatureId(
                feature_id if isinstance(feature_id, UUID) else UUID(str(feature_id))
            )
            if fid in result:
                raise IndicatorWorkerError(
                    f"indicator {spec.slug!r}: duplicate feature_id={fid}"
                )
            result[fid] = value
            if value is not None and flag != "ok":
                flags[fid] = flag
        return result, flags
    return intermediate_values(spec, kernel_rows)


def _record_values_digest(
    spec: IndicatorSpec,
    kernel_rows: IndicatorResultBatch | list[Any],
    lineage: dict[str, Any],
) -> None:
    """Stamp the digest of the values about to be stored, which consumers are
    keyed on (``_values_digest``), into the completion lineage."""
    with task_performance_phase("persist_results.values_digest"):
        lineage[VALUES_DIGEST_KEY] = result_values_digest(spec, kernel_rows)


class IndicatorWorker:
    """Single-indicator imperative shell.

    Durable state is repository-owned. A worker may share immutable canonical
    inputs and derived artifacts across the indicators of one orchestration
    phase; both caches are run-scoped and are released by the orchestrator.
    The planner + orchestrator own multi-indicator scheduling.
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
        input_cache: Any | None = None,
        artifact_cache: RunScopedArtifactCache | None = None,
        ephemeral_results: RunScopedEphemeralResults | None = None,
        software: Mapping[str, str] | None = None,
    ) -> None:
        self._backend = project_backend
        self._project_id = project_id
        self._config_snapshot_id = config_snapshot_id
        self._registry = registry
        self._scratch_dir = scratch_dir
        self._code_version = code_version
        # What every result set records it was computed with
        # (``_code_identity.software_versions``). The orchestrator passes the
        # deployment's (its tippecanoe path); a direct caller gets the defaults.
        self._software = dict(software) if software is not None else None
        # ``input_cache`` (RunScopedInputCache) shares canonical reads across
        # the indicators of one dispatch — see _input_cache.py for the safety
        # model. None keeps per-call resolution (direct use, tests). The
        # reuse-key digests share the same cache so each distinct digest runs
        # once per phase.
        self._input_cache = input_cache
        self._artifact_cache = (
            artifact_cache if artifact_cache is not None else RunScopedArtifactCache()
        )
        self._persist_intermediates = persist_sample_grain_override()
        # Compute intermediates (sample-grain results) live here for the run
        # instead of on disk; the resolver reads the same store when a consumer
        # asks for one. Owned by the worker rather than the orchestrator
        # because the worker is what a direct caller (tests, a single-indicator
        # invocation) already constructs.
        self._ephemeral = ephemeral_results or RunScopedEphemeralResults()
        self._resolver = InputResolver(
            project_backend,
            registry,
            input_cache=input_cache,
            ephemeral_results=self._ephemeral,
        )

    @property
    def persist_intermediates(self) -> bool:
        """Phase-frozen research override, shared with post-publication retention."""
        return self._persist_intermediates

    def adopt_completed_result(
        self,
        result: IndicatorResultSetRow,
        *,
        task_id: TaskId,
        parameters_json: dict[str, Any] | None = None,
        methodology: str = DEFAULT_METHODOLOGY,
        unavailable_upstreams: set[str] | None = None,
        upstream_result_sets: Mapping[str, IndicatorResultSetId] | None = None,
    ) -> None:
        """Restore lazy values for a reused or resumed rowless result.

        No task transitions or result writes: the stored identity stays fixed.
        Check the stored marker, not today's persistence override, because
        enabling persistence does not give historical rowless sets any rows.
        """
        if EPHEMERAL_LINEAGE_KEY not in (result.lineage_json or {}):
            return
        kernel = self._registry.get(result.indicator_slug)
        spec: IndicatorSpec = kernel.__indicator_spec__  # type: ignore[attr-defined]
        params = self._validate_params(spec, parameters_json or {})
        policy = resolve_methodology(methodology)
        self._ephemeral.put_thunk(
            result.id,
            lambda: self._recompute_values(  # its flags are not kept
                spec,
                kernel,
                params,
                result_set_id=result.id,
                task_id=task_id,
                scenario_id=result.scenario_id,
                network_mode=result.network_mode,
                unavailable_upstreams=unavailable_upstreams,
                policy=policy,
                upstream_result_sets=upstream_result_sets,
            )[0],
        )

    def run_indicator(
        self,
        slug: str,
        *,
        task_id: TaskId | None = None,
        scenario_id: ScenarioId | None = None,
        network_mode: str | None = None,
        parameters_json: dict[str, Any] | None = None,
        unavailable_upstreams: set[str] | None = None,
        methodology: str = DEFAULT_METHODOLOGY,
        upstream_result_sets: Mapping[str, IndicatorResultSetId] | None = None,
    ) -> Any:
        """Run a single indicator end-to-end. Returns the
        ``IndicatorResultSetRow`` for the (running or freshly completed)
        result_set. A matching active result_set for ``(slug, fingerprint,
        scenario_id, network_mode)`` is reused without re-running the kernel.

        ``methodology``: the project's science version. Its rules are merged
        into ``params_json`` AFTER model validation (param models are
        ``extra="forbid"``) as ``methodology_policy``, the SHA-256 of the
        resolved policy, which carries them into the reuse key, the input
        fingerprint, ``parameters_hash`` and the persisted ``parameters_json``
        in one move: a change to the rules the project runs under mints new
        result sets, and a change to another version's does not. A
        non-default version is also named, as ``methodology``; its absence
        means ``legacy_v0``.

        Every result set, ``legacy_v0``'s included, also records in its
        ``lineage_json`` the rules and the software it was computed with:
        ``methodology`` (``methodology_identity``: the version, the SHA-256 of
        its policy and, for ``legacy_v4_16``, how many rules are aligned),
        ``software`` (``software_versions``) and ``code`` (its own code
        identity, the term its reuse key hashes, for the impact preview to
        compare with the deployed code). No key or fingerprint reads them.

        ``unavailable_upstreams``: slugs whose result_sets must not be consumed
        this run (project-disabled + failed earlier in the run) — enforced by
        ``InputResolver`` (see its docstring for the stale-epoch rationale).

        ``upstream_result_sets``: the sets that succeeded in this run, by slug.
        Upstream inputs bind to these, in the reuse key and in resolution alike;
        a slug not in the map is absent (``bound_upstream_result_set``).
        """
        with task_performance_phase("load_spec_and_validate"):
            kernel = self._registry.get(slug)
            spec: IndicatorSpec = kernel.__indicator_spec__  # type: ignore[attr-defined]
            effective_task_id = task_id or TaskId(new_row_id())

            params = self._validate_params(spec, parameters_json or {})
            # Persist + fingerprint use the JSON-serialisable form of the params; the
            # kernel receives the typed model instance (or plain dict when
            # spec.parameters_model is None).
            policy = resolve_methodology(methodology)
            params_json = effective_params_json(params, policy)
            identity: dict[str, Any] = {
                "methodology": methodology_identity(policy),
                "software": (
                    self._software
                    if self._software is not None
                    else software_versions()
                ),
                "code": indicator_code_version(spec),
            }
        # Cheap structural reuse key FIRST: the same change signals as the
        # detailed fingerprint, derived from per-alias SQL digests without
        # materialising any input rows. ``None`` (scenario runs, undigestable
        # shapes, any derivation error) falls back to the full
        # resolve-then-fingerprint path unchanged — a None costs time, never
        # correctness. When a key exists it IS the persisted
        # input_fingerprint (same column, same guard); the detailed row-level
        # fingerprint is still computed on every real compute and stored in
        # the result set's lineage for auditing.
        with task_performance_phase("reuse_check"):
            fingerprint = compute_reuse_key(
                spec,
                params_json,
                backend=self._backend,
                registry=self._registry,
                scenario_id=scenario_id,
                network_mode=network_mode,
                unavailable_upstreams=unavailable_upstreams,
                input_cache=self._input_cache,
                upstream_result_sets=upstream_result_sets,
            )
        reuse_key_used = fingerprint is not None
        resolved_inputs: dict[str, Any] | None = None
        if fingerprint is None:
            with task_performance_phase("resolve_inputs"):
                resolved_inputs = self._resolver.resolve(
                    spec,
                    scenario_id=scenario_id,
                    network_mode=network_mode,
                    unavailable_upstreams=unavailable_upstreams,
                    policy=policy,
                    upstream_result_sets=upstream_result_sets,
                )
            with task_performance_phase("fingerprint_inputs"):
                fingerprint = compute_input_fingerprint(
                    spec, params_json, resolved_inputs, scenario_id, network_mode
                )
        params_hash = canonical_digest(params_json)

        # Duplicate-run guard: reuse an existing result_set for this
        # (slug, fingerprint, scenario_id, network_mode) instead of re-running.
        with task_performance_phase("duplicate_guard"):
            existing = self._backend.indicator_result.find_active_result_set(
                indicator_slug=slug,
                input_fingerprint=fingerprint,
                scenario_id=scenario_id,
                network_mode=network_mode,
            )
        ephemeral = is_ephemeral_spec(
            spec, persist_intermediates=self._persist_intermediates
        )
        if existing is not None:
            stands = self._backend.grid_layers.holds(existing)
            if existing.status == "succeeded" and stands:
                recorder = current_task_performance()
                if recorder is not None:
                    recorder.increment("reused_result_set")
                self.adopt_completed_result(
                    existing,
                    task_id=effective_task_id,
                    parameters_json=parameters_json,
                    methodology=methodology,
                    unavailable_upstreams=unavailable_upstreams,
                    upstream_result_sets=upstream_result_sets,
                )
                return existing
            if existing.status == "succeeded" and self._write_lost_layer(
                spec,
                kernel,
                params,
                existing,
                task_id=effective_task_id,
                unavailable_upstreams=unavailable_upstreams,
                policy=policy,
                upstream_result_sets=upstream_result_sets,
            ):
                return existing
            # A previous worker can die after opening a result_set but before
            # completing it. Reusing that ``running`` row as task success makes
            # downstream inputs fail because they correctly look for
            # ``succeeded`` upstreams. Orchestration already allows one in-flight
            # run per project, so a matching running row observed by a later task
            # is stale; retire it and recompute. So is a succeeded one of an earlier
            # grid, or whose lost values no longer come out the same.
            self._backend.indicator_result.complete_result_set(
                existing.id,
                status="failed",
                completed_at=datetime.now(UTC),
                lineage_json={
                    **(existing.lineage_json or {}),
                    "reason": (
                        "stale_running_duplicate_recomputed"
                        if stands
                        else "grid_layer_unavailable_recomputed"
                    ),
                },
            )

        # Reuse-key hit missed: a real compute is needed, so resolve now (the
        # fallback path resolved already, before fingerprinting).
        if resolved_inputs is None:
            with task_performance_phase("resolve_inputs"):
                resolved_inputs = self._resolver.resolve(
                    spec,
                    scenario_id=scenario_id,
                    network_mode=network_mode,
                    unavailable_upstreams=unavailable_upstreams,
                    policy=policy,
                    upstream_result_sets=upstream_result_sets,
                )

        with task_performance_phase("open_result_set"):
            rs = self._backend.indicator_result.open_result_set(
                indicator_slug=slug,
                # Hoisted above: context, result set and error lineage must all
                # name the same task.
                task_run_id=effective_task_id,
                scenario_id=scenario_id,
                network_mode=network_mode,
                config_snapshot_id=self._config_snapshot_id,
                parameters_hash=params_hash,
                parameters_json=params_json,
                input_fingerprint=fingerprint,
                code_version=self._code_version,
                lineage_json=identity,
            )

        phase = "build_context"
        try:
            with task_performance_phase("build_context"):
                ctx = self._build_context(
                    spec,
                    rs.id,
                    effective_task_id,
                    scenario_id,
                    network_mode,
                    methodology_policy=policy,
                )
            phase = "kernel"
            # Drain the kernel BEFORE the write transaction opens. Leaving it
            # lazy pushes the kernel body inside write_results_and_complete's
            # transaction, so one producer holds a write transaction for its
            # whole runtime and independent producers stop overlapping —
            # test_parallel_dispatch_runs_independent_producers_concurrently
            # deadlocks on exactly that. Only the row *mapping* streams.
            with task_performance_phase("kernel"):
                kernel_rows, output_mode = self._run_kernel(
                    spec, kernel, ctx, resolved_inputs, params
                )
                recorder = current_task_performance()
                if recorder is not None:
                    recorder.increment(f"result_mode_{output_mode}")
                    recorder.increment("result_row_count", len(kernel_rows))
            phase = "persist_results"
            # Audit trail: on the reuse-key path the persisted
            # input_fingerprint is the structural key, so record the detailed
            # row-level fingerprint alongside the results (compute-path only —
            # cache hits never pay it).
            completion_lineage = dict(identity)
            if reuse_key_used:
                with task_performance_phase("fingerprint_inputs"):
                    completion_lineage["audit_row_fingerprint"] = (
                        compute_input_fingerprint(
                            spec,
                            params_json,
                            resolved_inputs,
                            scenario_id,
                            network_mode,
                        )
                    )
            with task_performance_phase("persist_results"):
                if ephemeral:
                    return self._complete_ephemeral(
                        spec,
                        rs.id,
                        kernel_rows,
                        completion_lineage=completion_lineage,
                        scenario_id=scenario_id,
                    )
                if spec.result_grain == "grid_cell":
                    values, flags = _values_from_kernel_output(spec, rs.id, kernel_rows)
                    return self._backend.indicator_result.complete_result_set(
                        rs.id,
                        status="succeeded",
                        completed_at=datetime.now(UTC),
                        lineage_json=completion_lineage,
                        # A kernel that found nothing has no values to store.
                        grid_layer=self._put_layer(values, flags) if values else None,
                    )
                if isinstance(kernel_rows, IndicatorResultBatch):
                    # Mapped first, so its contract checks raise before
                    # anything is digested.
                    batch = to_persisted_batch(spec, rs.id, kernel_rows)
                    if kernel_rows.nulls is None or not any(kernel_rows.nulls):
                        _record_values_digest(spec, kernel_rows, completion_lineage)
                        return self._backend.indicator_result.write_batch_and_complete(
                            rs.id,
                            batch,
                            completed_at=datetime.now(UTC),
                            lineage_json=completion_lineage,
                        )
                _record_values_digest(spec, kernel_rows, completion_lineage)
                if isinstance(kernel_rows, IndicatorResultBatch):
                    # Nulls are rows of their own (flag and lineage), which
                    # the columnar write does not carry.
                    kernel_rows = batch_rows(kernel_rows)
                persisted_rows = iter_persisted_rows(spec, rs.id, kernel_rows)
                return self._backend.indicator_result.write_results_and_complete(
                    rs.id,
                    persisted_rows,
                    completed_at=datetime.now(UTC),
                    lineage_json=completion_lineage,
                )
        except IndicatorAbortedError:
            # An operator cancellation, not a kernel fault: the result-set
            # vocabulary has a "cancelled" terminal for exactly this, and an
            # ``error`` blob here would misrecord the operator's action as a
            # failure in lineage. Same best-effort discipline as below.
            try:
                self._backend.indicator_result.complete_result_set(
                    rs.id,
                    status="cancelled",
                    completed_at=datetime.now(UTC),
                    lineage_json={
                        **identity,
                        "cancelled": {
                            "indicator_slug": slug,
                            "task_id": str(effective_task_id),
                            "phase": phase,
                        },
                    },
                )
            except Exception:
                _log.exception(
                    "failed to mark result_set %s cancelled after abort", rs.id
                )
            raise
        except Exception as exc:
            # Best-effort: a failure marking the set failed must not replace
            # the kernel's exception (the task row records the root cause);
            # reconciliation flips any leftover ``running`` set on next open.
            try:
                self._backend.indicator_result.complete_result_set(
                    rs.id,
                    status="failed",
                    completed_at=datetime.now(UTC),
                    lineage_json={
                        **identity,
                        "error": {
                            "type": type(exc).__name__,
                            "message": str(exc),
                            "indicator_slug": slug,
                            "task_id": str(effective_task_id),
                            "phase": phase,
                        },
                    },
                )
            except Exception:
                _log.exception(
                    "failed to mark result_set %s failed after kernel error", rs.id
                )
            raise

    def _run_kernel(
        self,
        spec: IndicatorSpec,
        kernel: Any,
        ctx: IndicatorContext,
        resolved_inputs: Mapping[str, Any],
        params: Any,
    ) -> tuple[IndicatorResultBatch | list[Any], str]:
        """The rows of one kernel, drained, and the shape they came in."""
        rows, mode = _materialize_kernel_output(
            spec,
            kernel(ctx, {a: r.data for a, r in resolved_inputs.items()}, params),
        )
        min_inside = ctx.methodology.grid_cell_min_inside
        if min_inside is not None and spec.result_grain == "grid_cell":
            # Legacy keeps a grid cell in its summaries only when enough of it
            # lies inside the region; the rest carry no indicator of any kind.
            rows = restrict_to_cells(
                rows,
                analysed_cell_ids(
                    self._backend, min_inside=min_inside, scenario_id=ctx.scenario_id
                ),
            )
        return rows, mode

    # ---- values of a set that stands --------------------------------

    def _write_lost_layer(
        self,
        spec: IndicatorSpec,
        kernel: Any,
        params: Any,
        result: IndicatorResultSetRow,
        **run: Any,
    ) -> bool:
        """Compute the values of ``result``, whose grid layer cannot be read, and
        write its file again. ``False`` when that gives another layer: other values, or
        another grid, which the digest covers too.

        The set stays published meanwhile: a failure here leaves every reader saying
        that the layer is missing, and the next run tries again."""
        values, flags = self._recompute_values(
            spec,
            kernel,
            params,
            result_set_id=result.id,
            scenario_id=result.scenario_id,
            network_mode=result.network_mode,
            **run,
        )
        digest, _ = self._put_layer(values, flags)
        return digest == result.grid_layer_digest

    def _put_layer(
        self,
        values: Mapping[FeatureId, float | None],
        flags: Mapping[FeatureId, QualityFlag],
    ) -> tuple[str, str]:
        """``GridLayers.put_result`` of a kernel's values."""
        layer: tuple[str, str] = self._backend.grid_layers.put_result(
            list(values), np.array(list(values.values()), dtype=float), flags
        )
        return layer

    # ---- compute intermediates --------------------------------------

    def _complete_ephemeral(
        self,
        spec: IndicatorSpec,
        result_set_id: IndicatorResultSetId,
        kernel_rows: IndicatorResultBatch | list[Any],
        *,
        completion_lineage: dict[str, Any] | None,
        scenario_id: ScenarioId | None = None,
    ) -> Any:
        """Complete a compute intermediate: values to the run store, no rows.

        The result_set is still opened, fingerprinted and completed exactly as a
        persisted one — the duplicate guard, the supersede chain and the
        lineage ledger all keep working. Only ``curated.indicator_result``
        stays empty, and the lineage says so.
        """
        values, _ = _values_from_kernel_output(spec, result_set_id, kernel_rows)
        self._validate_intermediate_features(spec, values, scenario_id=scenario_id)
        self._ephemeral.put(result_set_id, values)
        recorder = current_task_performance()
        if recorder is not None:
            recorder.increment("ephemeral_row_count", len(values))
        lineage = dict(completion_lineage or {})
        # Digested as the rows it would have stored, so its consumers are keyed
        # the same way whether it is held in memory or written.
        _record_values_digest(spec, kernel_rows, lineage)
        lineage[EPHEMERAL_LINEAGE_KEY] = spec.result_grain
        # The count the rows would have had: the only trace of the intermediate's
        # size once it is not on disk, and what a certify run compares.
        lineage["ephemeral_row_count"] = len(values)
        return self._backend.indicator_result.complete_result_set(
            result_set_id,
            status="succeeded",
            completed_at=datetime.now(UTC),
            lineage_json=lineage,
        )

    def _recompute_values(
        self,
        spec: IndicatorSpec,
        kernel: Any,
        params: Any,
        *,
        result_set_id: IndicatorResultSetId,
        task_id: TaskId,
        scenario_id: ScenarioId | None,
        network_mode: str | None,
        unavailable_upstreams: set[str] | None,
        policy: MethodologyPolicy,
        upstream_result_sets: Mapping[str, IndicatorResultSetId] | None,
    ) -> tuple[dict[FeatureId, float | None], dict[FeatureId, QualityFlag]]:
        """Re-run the kernel of a set that stands: a reused intermediate a consumer
        needs, or a grid result whose file is gone.

        Deliberately NOT a second ``run_indicator``: the result_set already
        exists and its identity is what every downstream fingerprint was built
        from. Opening a new one to hold values that are thrown away again would
        supersede a set the consumer is mid-way through resolving. So this
        resolves, computes and returns — no lifecycle, no writes.
        """
        _log.info(
            "recomputing the values of %s (result_set %s): the set stands and "
            "they are not stored",
            spec.slug,
            result_set_id,
        )
        resolved = self._resolver.resolve(
            spec,
            scenario_id=scenario_id,
            network_mode=network_mode,
            unavailable_upstreams=unavailable_upstreams,
            policy=policy,
            upstream_result_sets=upstream_result_sets,
        )
        ctx = self._build_context(
            spec,
            result_set_id,
            task_id,
            scenario_id,
            network_mode,
            methodology_policy=policy,
        )
        kernel_rows, _mode = self._run_kernel(spec, kernel, ctx, resolved, params)
        values, flags = _values_from_kernel_output(spec, result_set_id, kernel_rows)
        self._validate_intermediate_features(spec, values, scenario_id=scenario_id)
        return values, flags

    def _validate_intermediate_features(
        self,
        spec: IndicatorSpec,
        values: dict[Any, float | None],
        *,
        scenario_id: ScenarioId | None,
    ) -> None:
        if scenario_id is None and self._input_cache is None:
            self._backend.indicator_result.validate_feature_ids(values)
            return

        # Canonical inputs are phase-stable. Share one narrow ID projection
        # rather than repeating the same FK query for every sample producer.
        # Scenario additions must use the effective overlay, not baseline IDs.
        def load() -> frozenset[FeatureId]:
            return frozenset(
                self._backend.feature.list_current_feature_ids(
                    feature_type_slug=spec.result_grain, scenario_id=scenario_id
                )
            )

        known = (
            load()
            if self._input_cache is None
            else self._input_cache.get_or_load(
                ("result_feature_ids", spec.result_grain, scenario_id), load
            )
        )
        missing = values.keys() - known
        if not missing:
            return
        if scenario_id is None:
            # Persisted FK checks allow historical features and do not require
            # the declared grain. Preserve that contract for IDs not proved by
            # the current-grain snapshot; never silently accept an unknown ID.
            self._backend.indicator_result.validate_feature_ids(missing)
        else:
            from ghsci.storage._fk import unknown_feature_ids_error

            raise unknown_feature_ids_error("indicator_result", missing)

    # ---- internals --------------------------------------------------

    def _validate_params(self, spec: IndicatorSpec, raw: dict[str, Any]) -> Any:
        """Validate the raw params against the spec's parameters_model and return
        the **model instance** (not a dict): every kernel with a
        parameters_model accesses params by attribute, so returning the model
        preserves type-safety (the benchmark suite surfaced the dict-vs-model
        AttributeError on Family-1 access scores)."""
        return validate_params(
            spec.parameters_model,
            raw,
            on_error=lambda msg: IndicatorWorkerError(
                f"indicator {spec.slug!r} params failed validation: {msg}"
            ),
        )

    def _build_context(
        self,
        spec: IndicatorSpec,
        result_set_id: IndicatorResultSetId,
        task_id: TaskId,
        scenario_id: ScenarioId | None,
        network_mode: str | None = None,
        methodology_policy: MethodologyPolicy | None = None,
    ) -> IndicatorContext:
        return IndicatorContext(
            project_id=self._project_id,
            task_id=task_id,
            result_set_id=result_set_id,
            indicator_slug=spec.slug,
            code_version=self._code_version,
            config_snapshot_id=self._config_snapshot_id,
            scenario_id=scenario_id,
            network_mode=network_mode,
            work_dir=self._scratch_dir / spec.slug / "work",
            artifacts_dir=self._scratch_dir / spec.slug / "artifacts",
            shared_artifacts=self._artifact_cache,
            methodology=methodology_policy or resolve_methodology(DEFAULT_METHODOLOGY),
        )


__all__ = ["IndicatorWorker", "IndicatorWorkerError"]
