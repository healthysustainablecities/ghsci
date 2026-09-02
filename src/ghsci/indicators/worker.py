"""Indicator worker — imperative shell around the pure kernel core.

Per ``docs/architecture/10_INDICATOR_EXECUTION.md`` "Worker contract": the
worker is the only layer that performs canonical I/O for one indicator request.
It (1) resolves typed inputs (``InputResolver``), (2) fingerprints them
(``compute_input_fingerprint``), (3) reuses a matching active result_set if one
exists (duplicate-run guard), else (4) opens a new ``running`` result_set,
invokes the kernel, writes the mapped rows (``to_persisted_rows``), and
transitions to ``succeeded`` — or to ``failed`` + re-raise on any exception.

Input resolution, fingerprinting, and result-row mapping live in the
``_input_resolver`` / ``_input_fingerprint`` / ``_result_writer`` collaborators;
this module is the lifecycle shell that composes them. Still deferred:
``AssetInput`` / ``ParameterInput`` resolution; transitive (closure-walk)
grouping; cancellation + OpenLineage emission; materialization triggers.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghsci._hashing import canonical_digest
from ghsci._params import validate_params
from ghsci.indicators._abort import IndicatorAbortedError
from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators._input_fingerprint import compute_input_fingerprint
from ghsci.indicators._input_resolver import InputResolver
from ghsci.indicators._result_writer import (
    auto_columnar_batch,
    iter_persisted_rows,
    to_persisted_batch,
)
from ghsci.indicators._reuse_key import compute_reuse_key
from ghsci.indicators._worker_errors import IndicatorWorkerError
from ghsci.indicators.decorator import IndicatorSpec
from ghsci.indicators.idl import IndicatorContext, IndicatorResultBatch
from ghsci.indicators.methodology import (
    DEFAULT_METHODOLOGY,
    MethodologyPolicy,
    resolve_methodology,
)
from ghsci.indicators.registry import IndicatorRegistry
from ghsci.performance import current_task_performance, task_performance_phase
from ghsci.storage.duckdb.scratch import DuckdbAnalyticalScratch
from ghsci.storage.ids import (
    ConfigSnapshotId,
    IndicatorResultSetId,
    ProjectId,
    ScenarioId,
    TaskId,
    new_row_id,
)

_log = logging.getLogger("ghsci.indicators.worker")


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
    ) -> None:
        self._backend = project_backend
        self._project_id = project_id
        self._config_snapshot_id = config_snapshot_id
        self._registry = registry
        self._scratch_dir = scratch_dir
        self._code_version = code_version
        # ``input_cache`` (RunScopedInputCache) shares canonical reads across
        # the indicators of one dispatch — see _input_cache.py for the safety
        # model. None keeps per-call resolution (direct use, tests). The
        # reuse-key digests share the same cache so each distinct digest runs
        # once per phase.
        self._input_cache = input_cache
        self._artifact_cache = artifact_cache or RunScopedArtifactCache()
        self._resolver = InputResolver(
            project_backend, registry, input_cache=input_cache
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
    ) -> Any:
        """Run a single indicator end-to-end. Returns the
        ``IndicatorResultSetRow`` for the (running or freshly completed)
        result_set. A matching active result_set for ``(slug, fingerprint,
        scenario_id, network_mode)`` is reused without re-running the kernel.

        ``methodology``: the project's science version. Non-default versions
        are merged into ``params_json`` AFTER model validation (param models
        are ``extra="forbid"``), which carries the version into the reuse key,
        the input fingerprint, ``parameters_hash`` and the persisted
        ``parameters_json`` in one move — a methodology change mints new
        result sets. ``legacy_v0`` adds nothing, so pre-versioning result
        sets, hashes and fingerprints stay byte-identical; the ABSENT key
        means ``legacy_v0`` by definition.

        ``unavailable_upstreams``: slugs whose result_sets must not be consumed
        this run (project-disabled + failed earlier in the run) — enforced by
        ``InputResolver`` (see its docstring for the stale-epoch rationale).
        """
        with task_performance_phase("load_spec_and_validate"):
            kernel = self._registry.get(slug)
            spec: IndicatorSpec = kernel.__indicator_spec__  # type: ignore[attr-defined]
            effective_task_id = task_id or TaskId(new_row_id())

            params = self._validate_params(spec, parameters_json or {})
            # Persist + fingerprint use the JSON-serialisable form of the params; the
            # kernel receives the typed model instance (or plain dict when
            # spec.parameters_model is None).
            params_json: dict[str, Any] = (
                params.model_dump(mode="json")
                if hasattr(params, "model_dump")
                else dict(params)
            )
            policy = resolve_methodology(methodology)
            if policy.version != DEFAULT_METHODOLOGY:
                params_json["methodology"] = policy.version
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
        if existing is not None:
            if existing.status == "succeeded":
                return existing
            # A previous worker can die after opening a result_set but before
            # completing it. Reusing that ``running`` row as task success makes
            # downstream inputs fail because they correctly look for
            # ``succeeded`` upstreams. Orchestration already allows one in-flight
            # run per project, so a matching running row observed by a later task
            # is stale; retire it and recompute.
            self._backend.indicator_result.complete_result_set(
                existing.id,
                status="failed",
                completed_at=datetime.now(UTC),
                lineage_json={"reason": "stale_running_duplicate_recomputed"},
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
            )

        phase = "build_context"
        # One disposable in-memory database per indicator, for kernels that
        # reduce a large intermediate relationally. Lazy: an indicator that
        # never touches it never opens a connection. Closed in the outer
        # ``finally`` so a failing kernel cannot leak it.
        scratch = DuckdbAnalyticalScratch()
        try:
            with task_performance_phase("build_context"):
                ctx = self._build_context(
                    spec,
                    rs.id,
                    effective_task_id,
                    scenario_id,
                    network_mode,
                    scratch=scratch,
                    methodology_policy=policy,
                )
            phase = "kernel"
            kernel_inputs = {
                alias: resolved.data for alias, resolved in resolved_inputs.items()
            }
            # Drain the kernel BEFORE the write transaction opens. Leaving it
            # lazy pushes the kernel body inside write_results_and_complete's
            # transaction, so one producer holds a write transaction for its
            # whole runtime and independent producers stop overlapping —
            # test_parallel_dispatch_runs_independent_producers_concurrently
            # deadlocks on exactly that. Only the row *mapping* streams.
            with task_performance_phase("kernel"):
                kernel_output = kernel(ctx, kernel_inputs, params)
                kernel_rows: IndicatorResultBatch | list[Any]
                output_mode: str
                if isinstance(kernel_output, IndicatorResultBatch):
                    kernel_rows = kernel_output
                    output_mode = "columnar_explicit"
                else:
                    materialized = list(kernel_output)
                    adapted = auto_columnar_batch(spec, materialized)
                    kernel_rows = adapted or materialized
                    output_mode = "columnar_adapted" if adapted else "rows"
                recorder = current_task_performance()
                if recorder is not None:
                    recorder.increment(f"result_mode_{output_mode}")
                    recorder.increment("result_row_count", len(kernel_rows))
            phase = "persist_results"
            # Audit trail: on the reuse-key path the persisted
            # input_fingerprint is the structural key, so record the detailed
            # row-level fingerprint alongside the results (compute-path only —
            # cache hits never pay it).
            completion_lineage: dict[str, Any] | None = None
            if reuse_key_used:
                with task_performance_phase("fingerprint_inputs"):
                    completion_lineage = {
                        "audit_row_fingerprint": compute_input_fingerprint(
                            spec,
                            params_json,
                            resolved_inputs,
                            scenario_id,
                            network_mode,
                        )
                    }
            with task_performance_phase("persist_results"):
                if isinstance(kernel_rows, IndicatorResultBatch):
                    return self._backend.indicator_result.write_batch_and_complete(
                        rs.id,
                        to_persisted_batch(spec, rs.id, kernel_rows),
                        completed_at=datetime.now(UTC),
                        lineage_json=completion_lineage,
                    )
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
                        "cancelled": {
                            "indicator_slug": slug,
                            "task_id": str(effective_task_id),
                            "phase": phase,
                        }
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
                        "error": {
                            "type": type(exc).__name__,
                            "message": str(exc),
                            "indicator_slug": slug,
                            "task_id": str(effective_task_id),
                            "phase": phase,
                        }
                    },
                )
            except Exception:
                _log.exception(
                    "failed to mark result_set %s failed after kernel error", rs.id
                )
            raise
        finally:
            scratch.close()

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
        scratch: Any | None = None,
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
            scratch=scratch,
            methodology=methodology_policy or resolve_methodology(DEFAULT_METHODOLOGY),
        )


__all__ = ["IndicatorWorker", "IndicatorWorkerError"]
