"""Sequential in-process orchestrator.

Per ``12_ORCHESTRATION.md`` "Execution semantics". Slice 1 ships the
minimum-viable dispatch path:

1. ``open_run`` writes a ``pending`` row, builds the DAG, persists
   the ``tasks`` rows, marks the run ``running``.
2. ``dispatch`` walks loaders in topological order via the existing
   ``LoaderRunner`` (preserving its upstream-result sharing), then
   computes each indicator via ``IndicatorWorker``.
3. Each task row is transitioned through ``ready → running →
   succeeded|failed``. The cross-DB ``ingestion_run_id`` /
   ``indicator_result_set_id`` is recorded on the matching task row
   so ``GET /runs/{id}/tasks`` can link to the per-project rows.
4. The run row aggregates to ``succeeded`` (all tasks succeeded),
   ``partial_success`` (some failed but no critical task), or
   ``failed`` (any failure cascades through skipped descendants;
   slice 1 treats every loader as critical).

Deferred (per ``12_ORCHESTRATION.md`` and the M6 slice plan):
- asyncio + ProcessPoolExecutor worker pools (slice 5+)
- SSE event emission (slice 3)
- Cooperative cancellation token (slice 3)
- Duplicate-run guard at task dispatch / resume-after-failure (slice 4)
- OpenLineage emission (slice 5)
- Per-task ``is_critical`` (slice 4 alongside resume drills)
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghsci.indicators import indicator_registry
from ghsci.indicators.worker import IndicatorWorker
from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.orchestration.dag import ApplyDagPlan, build_apply_dag
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    ProjectId,
    RunId,
    ScenarioId,
)
from ghsci.storage.interfaces.run import RunRow, RunStatus


class Orchestrator:
    """End-to-end apply driver.

    Holds references to a global backend (for run/task rows) and the
    matching project backend (for the loader + indicator runtime).
    Single-use per apply: the caller constructs one, runs it, then
    discards.
    """

    def __init__(
        self,
        *,
        global_backend: Any,
        project_backend: Any,
        project_id: ProjectId,
        config_snapshot_id: ConfigSnapshotId,
        scratch_dir: Path,
        code_version: str,
        loader_classes: list[type],
        indicator_slugs: list[str],
        sources: dict[str, DataSourceId],
        params_by_role: dict[str, dict[str, Any]] | None = None,
        scenario_id: ScenarioId | None = None,
        created_by: str = "api",
        trace_context: str | None = None,
    ) -> None:
        self._global = global_backend
        self._project = project_backend
        self._project_id = project_id
        self._config_snapshot_id = config_snapshot_id
        # ``scratch_dir`` is the *parent* under which a per-run
        # subdirectory is materialized lazily inside ``prepare()``
        # (once the real run_id is known). The constructor does no
        # filesystem I/O so callers who never dispatch — e.g., a
        # planner that only wants the DAG — pay nothing.
        self._scratch_root = scratch_dir
        self._code_version = code_version
        self._loader_classes = loader_classes
        self._indicator_slugs = indicator_slugs
        self._sources = sources
        self._params_by_role = params_by_role or {}
        self._scenario_id = scenario_id
        self._created_by = created_by
        self._trace_context = trace_context
        self._plan: ApplyDagPlan | None = None
        self._scratch_dir: Path | None = None

    def prepare(self) -> RunRow:
        """Open the run, build + persist the DAG, transition the run
        row to ``running``. Returns the (now-running) run row.

        Splits cleanly from ``dispatch`` so HTTP handlers can return
        ``run_id`` to the client *before* dispatch begins. Pair with
        ``dispatch(run_row.id, plan)`` from a background thread.

        Stores the materialized plan on ``self._plan`` so the caller
        doesn't need to round-trip it."""
        run_row = self._global.run.open_run(
            project_id=self._project_id,
            config_snapshot_id=self._config_snapshot_id,
            kind="apply",
            intent_json={
                "loader_node_refs": [
                    cls.__loader_spec__.integration_role  # type: ignore[attr-defined]
                    for cls in self._loader_classes
                ],
                "indicator_slugs": list(self._indicator_slugs),
            },
            scenario_id=self._scenario_id,
            created_by=self._created_by,
            code_version=self._code_version,
            trace_context=self._trace_context,
        )

        plan = build_apply_dag(
            run_id=run_row.id,
            loader_classes=self._loader_classes,
            indicator_slugs=self._indicator_slugs,
        )
        self._global.task.bulk_insert_tasks(plan.tasks)
        running_row: RunRow = self._global.run.mark_run_running(
            run_row.id, started_at=datetime.now(UTC)
        )
        self._plan = plan
        # Materialize the per-run scratch subdirectory now that we
        # have a real run_id. Lazy on prepare() (not __init__) so
        # planning-only callers don't leak directories.
        self._scratch_dir = self._scratch_root / str(run_row.id)
        self._scratch_dir.mkdir(parents=True, exist_ok=True)
        return running_row

    def dispatch(self) -> RunRow:
        """Execute the loader + indicator phases for the run prepared
        by ``prepare()``. Idempotent assertion: ``prepare`` must have
        been called first; otherwise raises ``RuntimeError``.

        Exceptions during loader/indicator execution are caught,
        attributed to the responsible task, and aggregated into a
        ``failed`` / ``partial_success`` run. The method itself does
        not raise on dispatch failures — the caller polls ``GET
        /runs/{id}`` to learn the outcome."""
        if self._plan is None:
            raise RuntimeError("dispatch() requires prepare() to have run first")

        terminal_status = self._dispatch(self._plan.tasks[0].run_id, self._plan)
        result: RunRow = self._global.run.complete_run(
            self._plan.tasks[0].run_id,
            status=terminal_status,
            completed_at=datetime.now(UTC),
        )
        return result

    def run(self) -> RunRow:
        """Synchronous shorthand: ``prepare`` then ``dispatch``. Used
        by integration tests; production callers go through the API
        which splits the two so the response can return early."""
        self.prepare()
        return self.dispatch()

    def _scratch_dir_or_raise(self) -> Path:
        """``self._scratch_dir`` is materialized in ``prepare()``;
        accessing it before ``prepare()`` would return ``None`` and
        silently create a subprocess-readable junk path inside the
        loader runtime. Fail loud instead."""
        if self._scratch_dir is None:
            raise RuntimeError(
                "scratch_dir is materialized inside prepare(); "
                "call prepare() before dispatch()"
            )
        return self._scratch_dir

    # ---- dispatch internals -----------------------------------------

    def _dispatch(self, run_id: RunId, plan: ApplyDagPlan) -> RunStatus:
        """Run loaders then indicators sequentially. Returns the
        terminal run status."""
        loader_failed = False
        any_failed = False

        # ---- Loader phase ------------------------------------------
        # LoaderRunner shares upstream results across the chain in
        # memory — we keep that contract and update each task row as
        # we go (rather than driving each loader through a separate
        # runner instance per task).
        runner = LoaderRunner(
            project_backend=self._project,
            project_id=self._project_id,
            config_snapshot_id=self._config_snapshot_id,
            orchestrator_run_id=run_id,
            scratch_dir=self._scratch_dir_or_raise(),
            code_version=self._code_version,
            registry=loader_registry,
        )

        loader_results: dict[str, Any] = {}
        for idx, (cls, tid) in enumerate(
            zip(plan.loader_classes, plan.loader_task_ids, strict=True)
        ):
            spec: Any = cls.__loader_spec__  # type: ignore[attr-defined]
            self._global.task.transition_ready([tid])
            self._global.task.mark_task_running(tid, started_at=datetime.now(UTC))
            try:
                loader_results = runner.run_one(
                    cls,
                    results=loader_results,
                    sources=self._sources,
                    params_by_role=self._params_by_role,
                )
                result = loader_results[spec.integration_role]
                self._global.task.complete_task(
                    tid,
                    status="succeeded",
                    completed_at=datetime.now(UTC),
                    ingestion_run_id=result.ingestion_run_id,
                )
            except Exception as exc:
                loader_failed = True
                any_failed = True
                self._global.task.complete_task(
                    tid,
                    status="failed",
                    completed_at=datetime.now(UTC),
                    error=str(exc),
                )
                for skip_tid in (
                    plan.loader_task_ids[idx + 1 :] + plan.indicator_task_ids
                ):
                    self._global.task.complete_task(
                        skip_tid,
                        status="skipped",
                        completed_at=datetime.now(UTC),
                        error=f"upstream task {tid} failed",
                    )
                break

        if loader_failed:
            return "failed"

        # ---- Indicator phase ---------------------------------------
        worker = IndicatorWorker(
            project_backend=self._project,
            project_id=self._project_id,
            config_snapshot_id=self._config_snapshot_id,
            registry=indicator_registry,
            scratch_dir=self._scratch_dir_or_raise(),
            code_version=self._code_version,
        )

        for slug, tid in zip(
            plan.indicator_slugs, plan.indicator_task_ids, strict=True
        ):
            self._global.task.transition_ready([tid])
            self._global.task.mark_task_running(tid, started_at=datetime.now(UTC))
            try:
                rs = worker.run_indicator(
                    slug,
                    task_id=tid,
                    scenario_id=self._scenario_id,
                )
                self._global.task.complete_task(
                    tid,
                    status="succeeded",
                    completed_at=datetime.now(UTC),
                    indicator_result_set_id=rs.id,
                )
            except Exception as exc:
                any_failed = True
                self._global.task.complete_task(
                    tid,
                    status="failed",
                    completed_at=datetime.now(UTC),
                    error=str(exc),
                )

        return "partial_success" if any_failed else "succeeded"
