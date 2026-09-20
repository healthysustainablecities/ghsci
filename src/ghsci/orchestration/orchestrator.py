"""In-process orchestrator: sequential loader chain + parallel indicator phase.

Per ``12_ORCHESTRATION.md`` "Execution semantics":

1. ``open_run`` writes a ``pending`` row, builds the DAG, persists
   the ``tasks`` rows, marks the run ``running``.
2. ``dispatch`` walks loaders in topological order via the existing
   ``LoaderRunner`` (preserving its upstream-result sharing), then runs the
   indicator phase over a bounded thread pool with ready-set scheduling
   (``_dispatch_indicators`` — ``deployment.executor.indicator_workers`` wide;
   1 = sequential). Threads are the right pool here, not processes: kernels
   are native-heavy (rustworkx/geopandas release the GIL for the hot parts)
   and share one read-only network graph, while the per-project DuckDB file
   allows a single writer process — its ``ThreadSafeConnection`` serializes
   statements across threads.
3. Each task row is transitioned through ``ready → running →
   succeeded|failed``. The cross-DB ``ingestion_run_id`` /
   ``indicator_result_set_id`` is recorded on the matching task row
   so ``GET /runs/{id}/tasks`` can link to the per-project rows.
4. The run row aggregates to ``succeeded`` (all tasks succeeded),
   ``partial_success`` (some indicators failed but the loader chain
   completed), or ``failed`` (any loader failed/was skipped). Loader
   failures are dependency-aware: a failed loader only skips its
   transitive dependents (by ``upstream_loaders``), so an independent
   loader failure no longer skips unrelated ready siblings. Because every
   indicator still
   depends on the full loader chain (conservative v1 task edge), any
   loader failure skips the whole indicator phase.

Deferred (per ``12_ORCHESTRATION.md`` and the M6 slice plan):
- Duplicate-run guard at task dispatch / resume-after-failure (slice 4)
- Per-task ``is_critical`` (slice 4 alongside resume drills)
"""

from __future__ import annotations

import concurrent.futures as _cf
import graphlib
import logging
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ghsci.diagnostics import FailureEnvelopeFactory, FailureRole
from ghsci.domain import SourceUpdateMode
from ghsci.indicators import indicator_registry
from ghsci.indicators._abort import IndicatorAbortedError, bind_abort_check
from ghsci.indicators.worker import IndicatorWorker
from ghsci.loaders import LoaderRunner, loader_registry

if TYPE_CHECKING:
    pass

from ghsci.orchestration.dag import (
    ApplyDagPlan,
    build_apply_dag,
)
from ghsci.orchestration.events import (
    OrchestratorBus,
    publish_run_status,
    publish_task_transition,
)
from ghsci.orchestration.lineage import (
    LineageEmitter,
    NullLineageEmitter,
    RunState,
    event_type_for_status,
    make_run_event,
)
from ghsci.orchestration.publication import (
    RunArtifactPublisher,
    ServingArtifactConfig,
)
from ghsci.orchestration.run_finalize import finalize_run
from ghsci.performance import (
    TaskPerformanceMetrics,
    TaskPerformanceRecorder,
    bind_task_performance,
)
from ghsci.redaction import Redactor
from ghsci.storage.errors import (
    DatabaseInvalidatedError,
    OrchestrationInvariantError,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IndicatorResultGenerationId,
    IndicatorResultSetId,
    ProjectId,
    RunId,
    ScenarioId,
    TaskId,
)
from ghsci.storage.interfaces.backend import (
    OrchestrationProgressBackend,
    ProjectBackend,
)
from ghsci.storage.interfaces.incident import FailureEnvelope
from ghsci.storage.interfaces.run import RunRow, RunStatus

_log = logging.getLogger("ghsci.orchestration")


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
        global_backend: OrchestrationProgressBackend,
        project_backend: ProjectBackend,
        project_id: ProjectId,
        config_snapshot_id: ConfigSnapshotId,
        scratch_dir: Path,
        artifact_dir: Path | None = None,
        cache_dir: Path | None = None,
        cache_catalog_path: Path | None = None,
        cache_enabled: bool = True,
        code_version: str,
        loader_classes: list[type],
        indicator_slugs: list[str],
        sources: dict[str, DataSourceId],
        params_by_role: dict[str, dict[str, Any]] | None = None,
        params_by_slug: dict[str, dict[str, Any]] | None = None,
        disabled_slugs: set[str] | None = None,
        indicator_max_workers: int = 1,
        loader_max_workers: int = 1,
        scenario_id: ScenarioId | None = None,
        network_mode: str | None = None,
        methodology: str = "legacy_v0",
        created_by: str = "api",
        trace_context: str | None = None,
        event_bus: OrchestratorBus | None = None,
        lineage_emitter: LineageEmitter | None = None,
        cleanup_paths_on_terminal: list[Path] | None = None,
        force_refresh: bool = False,
        source_update_mode: SourceUpdateMode = "use_available",
        serving: ServingArtifactConfig | None = None,
        envelope_factory: FailureEnvelopeFactory | None = None,
        on_project_database_invalidated: Callable[[], None] | None = None,
        completed_task_keys: set[str] | None = None,
    ) -> None:
        self._envelope_factory = envelope_factory or FailureEnvelopeFactory(
            redactor=Redactor(scratch_dir),
            runtime_manifest=dict,
        )
        """Builds a ``FailureEnvelope`` at each ``except`` site. Defaulted so
        existing callers keep working; production injects one carrying the real
        redactor, runtime manifest and diagnostics log URI."""
        self._on_project_database_invalidated = on_project_database_invalidated
        """Called once, AFTER the run is finalized, when the project database was
        invalidated.

        The orchestrator cannot evict the poisoned handle itself: it holds the
        narrow progress backend and the project backend, never the owning
        ``GlobalBackend`` that caches per-project connections. This matters for
        in-process runs (``indicator_computation``, ``report_generation``) which share the
        API's cached connection — without eviction, one failed run leaves every
        later read for that project failing until the API restarts."""
        self._db_invalidated = False
        """Set when a fatal invalidated the project database, in either phase.
        Drives fail-stop and the post-finalization eviction callback."""
        self._completed_task_keys = completed_task_keys or set()
        """node_refs of tasks a previous attempt durably completed. A resumed
        task's row is immutable here: it re-executes only to rebuild in-memory
        state, and no dispatch outcome may rewrite it."""
        self._resumed_task_ids: set[TaskId] = set()
        """Task ids of ``_completed_task_keys``, resolved once the plan exists.
        The single filter every terminal write path checks."""
        self._failure_envelopes: list[FailureEnvelope] = []
        """Envelopes recorded this run. Persisted as incidents once the incident
        ports land; already load-bearing for the ``_complete`` invariant."""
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
        self._artifact_root = artifact_dir
        self._cache_dir = cache_dir
        self._cache_catalog_path = cache_catalog_path
        """Cross-project durable cache root (``deployment.cache.dir``), threaded
        to ``LoaderRunner.cache_dir`` for Tier-1 source downloads."""
        self._cache_enabled = cache_enabled
        """``deployment.cache.enabled`` — threaded to ``LoaderRunner`` → the osmnx
        cache kill switch."""
        self._force_refresh = force_refresh
        self._source_update_mode = source_update_mode
        """Per-apply 'refresh sources' intent — see ``LoaderRunner.force_refresh``."""
        self._serving = serving or ServingArtifactConfig()
        """Serving-tiles directory key for an indicator-phase build.

        The workflow path splits loaders and indicators into separate
        orchestrator runs. Tiles are built during the INDICATOR run (so data
        preparation completes at its last loader), but must land in the
        directory the map client is told to fetch — ``tiles/<current
        data-preparation phase_run_id>/`` (see ``api.map_generation``). The
        workflow layer resolves that id and passes it here; ``None`` on the
        single-run path, which keys tiles by its own run id as before."""
        """Durable per-project artifact root, threaded into
        ``LoaderRunner.artifact_dir`` so loaders that produce
        durable side-artifacts referenced from canonical rows
        (NetworkLoader's pickled graph; future analogues) write
        outside the per-run scratch tree. Production callers
        derive this from ``deployment.storage.data_dir / 'artifacts'
        / <project_id>``; ``None`` is allowed (e.g. legacy tests
        without NetworkLoader in the plan), and the loader itself
        raises loud if it needs the root but doesn't have one."""
        self._code_version = code_version
        self._loader_classes = loader_classes
        self._indicator_slugs = indicator_slugs
        self._sources = sources
        self._params_by_role = params_by_role or {}
        # Per-indicator parameters (the indicator analogue of params_by_role).
        # Threaded into ``worker.run_indicator(parameters_json=…)`` so an
        # indicator's project-configured knobs (e.g. accessibility distance /
        # density buffer / destination criteria) reach its kernel. Empty for
        # indicators with no project overrides → spec-default params.
        self._params_by_slug = params_by_slug or {}
        # ``indicators.disabled`` for this run — folded into the resolver's
        # ``unavailable_upstreams`` so a disabled producer's frozen prior
        # result_set is never consumed (optional inputs fall back to the
        # absent container instead).
        self._disabled_slugs = disabled_slugs or set()
        # Indicator-phase thread-pool width (``deployment.executor.
        # indicator_workers`` in production; 1 = sequential). Kernels run
        # concurrently; project-DB statements stay serialized by
        # ``ThreadSafeConnection``, and the ready-set scheduler only submits a
        # slug once every ``IndicatorResultInput`` dependency is terminal.
        self._indicator_max_workers = max(1, indicator_max_workers)
        # Loader-phase width (``deployment.executor.loader_workers``;
        # 1 = the original sequential chain).
        self._loader_max_workers = max(1, loader_max_workers)
        self._scenario_id = scenario_id
        self._network_mode = network_mode
        self._methodology = methodology
        self._created_by = created_by
        self._trace_context = trace_context
        self._plan: ApplyDagPlan | None = None
        self._scratch_dir: Path | None = None
        self._run_id: RunId | None = None
        # (node_ref, error) for each task that FAILED this dispatch — the root
        # causes (cascade "skipped" tasks are excluded). Summarized into
        # ``run.error`` at terminal completion so a failed run explains itself
        # (the UI/runs-list shows WHY without a per-task drill-down). Reset per
        # ``dispatch()``.
        self._failures: list[tuple[str, str]] = []
        # ``None`` is allowed so unit/integration tests can run the
        # orchestrator without an SSE/cancellation surface; production
        # callers (FastAPI handler) always supply one.
        self._bus = event_bus
        # ``None`` falls through to a no-op emitter so the dispatch
        # path is branch-free; production wires File/HTTP emitter via
        # ``app.state.lineage_emitter``.
        self._lineage: LineageEmitter = lineage_emitter or NullLineageEmitter()
        # Files to unlink in the terminal handler regardless of run
        # outcome. Codex M6 review #16: the API's staged source
        # copies were leaking on the OWNER path (successful applies)
        # because cleanup only fired on replay / 409 exits. Now the
        # orchestrator owns the file's lifetime: stage handed in
        # here, unlinked when the run reaches terminal.
        self._cleanup_paths_on_terminal: list[Path] = list(
            cleanup_paths_on_terminal or []
        )

    def prepare(self, run_row: RunRow | None = None) -> RunRow:
        """Build + persist the DAG, transition the run row to
        ``running``. Returns the (now-running) run row.

        ``run_row`` (default ``None``) lets the caller open the run
        atomically (via
        ``RunRepository.open_run_if_none_in_flight``) BEFORE
        invoking the orchestrator. Production HTTP path passes a
        pre-opened row so the find-vs-open race documented in
        ``open_run_if_none_in_flight`` is closed end-to-end. Tests
        and the synchronous ``run()`` helper let the orchestrator
        open its own run for ergonomics — those callers don't have
        a concurrent-apply concern.

        Splits cleanly from ``dispatch`` so HTTP handlers can
        return ``run_id`` to the client *before* dispatch begins;
        pair with ``dispatch()`` from a background thread."""
        if run_row is None:
            # Self-opened rows (tests / run()) derive the kind from the
            # phases: no loaders + indicators only = an indicator_computation run.
            # Production passes a pre-opened row with the kind already set.
            self_kind: Any = (
                "indicator_computation"
                if not self._loader_classes and self._indicator_slugs
                else "data_preparation"
            )
            run_row = self._global.run.open_run(
                project_id=self._project_id,
                config_snapshot_id=self._config_snapshot_id,
                kind=self_kind,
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

        # All preparation steps after ``open_run`` are guarded — any
        # exception (DAG cycle, FK validation failure, scratch mkdir
        # error, ANY unanticipated error) must mark the durable run
        # ``failed`` before propagating. Otherwise the row sits
        # ``pending``, ``find_in_flight`` keeps treating it as
        # active, and subsequent applies are blocked until process
        # restart reconciliation. Codex M6 reviews #6 (mkdir) and #7
        # (DAG/task persistence) flagged narrower variants of this
        # invariant; the unified guard closes both.
        try:
            plan = build_apply_dag(
                run_id=run_row.id,
                loader_classes=self._loader_classes,
                indicator_slugs=self._indicator_slugs,
            )
            self._global.task.bulk_insert_tasks(plan.tasks)

            scratch_dir = self._scratch_root / str(run_row.id)
            scratch_dir.mkdir(parents=True, exist_ok=True)
            self._scratch_dir = scratch_dir

            # Codex M6 review #21: ``mark_run_running`` was outside
            # the guard, so a transient repo write failure between
            # tasks-inserted and run-marked-running stranded the run
            # in ``pending`` and blocked the project until startup
            # reconciliation. Folded into the same critical section.
            running_row: RunRow = self._global.run.mark_run_running(
                run_row.id, started_at=datetime.now(UTC)
            )
        except Exception as exc:
            self._global.run.complete_run(
                run_row.id,
                status="failed",
                completed_at=datetime.now(UTC),
                error=f"prepare failed: {type(exc).__name__}: {exc}",
            )
            raise
        self._plan = plan
        self._resumed_task_ids = {
            task.id for task in plan.tasks if task.node_ref in self._completed_task_keys
        }
        self._run_id = run_row.id
        self._publish_run_status(running_row.id, "running")
        self._emit_lineage(RunState.START, running_row.id)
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
        if self._plan is None or self._run_id is None:
            raise RuntimeError("dispatch() requires prepare() to have run first")

        run_id = self._run_id
        self._failures = []  # fresh per dispatch — drives the terminal run.error
        # Terminal-state guard (Codex M6 review #10): the per-task
        # loops in ``_dispatch`` catch loader/indicator failures,
        # but a repository write failure during a task transition
        # (or any other unexpected exception in the dispatch
        # surface) could escape. Without this guard, the run row
        # would stay ``running`` and ``find_in_flight`` would block
        # subsequent applies until startup reconciliation cleaned
        # it up. We catch any unexpected exception, mark the run
        # ``failed`` best-effort, and never let dispatch crash
        # without leaving the run terminal.
        try:
            terminal_status: RunStatus = self._dispatch(run_id, self._plan)
        except Exception as exc:
            _log.exception(
                "orchestrator dispatch crashed unexpectedly for run %s; "
                "marking failed best-effort",
                run_id,
            )
            return self._finalize(
                run_id, "failed", f"dispatch crashed: {type(exc).__name__}: {exc}"
            )
        # Explain a failed/partial run from the tasks that actually failed;
        # succeeded/cancelled carry no error.
        error = (
            self._failure_summary()
            if terminal_status in ("failed", "partial_success")
            else None
        )
        return self._finalize(run_id, terminal_status, error)

    def _finalize(self, run_id: RunId, status: RunStatus, error: str | None) -> RunRow:
        """Drive the run to its terminal state and run the terminal side-effects.

        Delegates the shared best-effort trio (``complete_run`` with retry-as-
        failed → publish SSE ``run_status`` → emit lineage → clear cancellation) to
        :func:`finalize_run` — the single source the worker supervisor and the API
        run-launcher also use, so the run-end sequence can't drift. The
        orchestrator-specific tail (staged-path cleanup, returning the row) stays
        here."""
        finalize_run(
            run_repo=self._global.run,
            bus=self._bus,
            run_id=run_id,
            status=status,
            error=error,
            retry_as_failed=True,
            emit_lineage=lambda final: self._emit_lineage(
                event_type_for_status(final), run_id
            ),
        )
        self._cleanup_terminal_paths()
        # AFTER the run is terminal and side-effects have run: evicting the
        # poisoned handle earlier could pull the connection out from under work
        # that is still settling.
        if self._db_invalidated:
            self._notify_database_invalidated()
        return self._global.run.get(run_id)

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
        terminal run status.

        Cancellation: between phases (and before each task within a
        phase) the orchestrator polls ``self._bus.is_cancelled``. On
        cancellation the remaining tasks transition to ``cancelled``
        and the run aggregates to ``cancelled``. Long kernels are
        covered separately: the same flag is bound as an abort probe
        around each kernel invocation (``ghsci.indicators._abort``),
        and the accessibility block iterators poll it between blocks —
        an in-flight minutes-long kernel exits as ``cancelled`` at its
        next block boundary instead of draining to completion. Short
        tasks keep the original boundary-only behaviour."""
        loader_failed = False
        any_failed = False
        cancelled = False
        # Access-time cutoff for the post-run artifact retention: every Tier-2
        # artifact the current configuration needs is built or touched after
        # this stamp (prefetch included — it starts inside this dispatch).
        dispatch_started = datetime.now(UTC)

        runner = LoaderRunner(
            project_backend=self._project,
            project_id=self._project_id,
            config_snapshot_id=self._config_snapshot_id,
            phase_run_id=run_id,
            scratch_dir=self._scratch_dir_or_raise(),
            artifact_dir=self._artifact_root,
            cache_dir=self._cache_dir,
            cache_catalog_path=self._cache_catalog_path,
            cache_enabled=self._cache_enabled,
            code_version=self._code_version,
            registry=loader_registry,
            force_refresh=self._force_refresh,
            source_update_mode=self._source_update_mode,
        )

        # Dependency-aware failure handling: a loader that fails (or is
        # skipped because one of ITS upstreams failed) only blocks its
        # transitive dependents — independent loaders ready on the same
        # graph keep running. ``failed_roles`` accumulates the
        # integration_role of every loader that failed/was-skipped;
        # because loaders run in topological order and a skipped loader
        # adds its own role to the set, a single direct-upstream check
        # propagates the block transitively. This is what stops an
        # unrelated loader failure from nuking ready siblings like
        # RasterGrid — only the failed loader's transitive dependents skip.
        failed_roles: set[str] = set()
        loader_results: dict[str, Any] = {}
        prefetch_pool: _cf.ThreadPoolExecutor | None = None
        # Bounded-concurrency dispatch over the SAME dependency graph the
        # sequential chain walked. ``loader_workers`` is 1 by default, which
        # degenerates this to the original one-at-a-time behaviour instead of
        # keeping a second code path alive. Raising it is only meaningful on a
        # backend whose writes are genuinely concurrent: DuckDB serialises every
        # write on a process-wide lock, so extra workers there add contention
        # and buy nothing (see ``DeploymentConfig.loader_workers``).
        #
        # Everything a worker touches is already isolated: scratch is
        # role-scoped (``LoaderRunner`` builds ``scratch_dir/<role>``), the
        # artifact cache is leased with a heartbeat and an atomic promote, and
        # ``run_one`` returns a NEW results dict rather than mutating the one it
        # was given. Task-row transitions, SSE publishes and the
        # ``loader_results`` merge all stay on this dispatch thread.
        by_role: dict[str, tuple[type, Any]] = {}
        for cls, tid in zip(plan.loader_classes, plan.loader_task_ids, strict=True):
            role_spec: Any = cls.__loader_spec__  # type: ignore[attr-defined]
            by_role[role_spec.integration_role] = (cls, tid)
        loader_sorter: graphlib.TopologicalSorter[str] = graphlib.TopologicalSorter()
        for role, (role_cls, _tid) in by_role.items():
            role_spec = role_cls.__loader_spec__  # type: ignore[attr-defined]
            # Only edges INSIDE the plan. An upstream that is not scheduled in
            # this run is already satisfied or not needed — the same assumption
            # the sequential topological order made.
            loader_sorter.add(
                role, *[u for u in role_spec.upstream_loaders if u in by_role]
            )
        loader_sorter.prepare()
        loader_max = max(1, min(self._loader_max_workers, len(by_role) or 1))
        loader_terminal: set[str] = set()
        loader_ready: deque[str] = deque()
        loader_in_flight: dict[_cf.Future[Any], str] = {}
        perf_by_role: dict[str, TaskPerformanceRecorder] = {}

        def _remaining_loader_tids() -> list[Any]:
            """Order-independent replacement for the sequential ``[idx:]`` slice."""
            return [t for r, (_c, t) in by_role.items() if r not in loader_terminal]

        def _run_loader(
            loader_cls: type,
            upstreams: dict[str, Any],
            performance: TaskPerformanceRecorder,
        ) -> dict[str, Any]:
            with (
                bind_task_performance(performance),
                # The same cooperative cancellation the indicator path binds,
                # for the same reason and against a worse case. The poll in the
                # scheduling loop only runs BETWEEN loaders, so a cancel landing
                # inside one waited for that loader to finish: a metro-scale
                # population grid materialises hundreds of thousands of cells in
                # a single task, and Cancel did nothing at all for its whole
                # duration while still reporting success.
                #
                # Binding is half of it — `raise_if_aborted` is a no-op unless
                # something is bound, so the loaders that poll it were polling
                # nothing.
                bind_abort_check(lambda: self._is_cancelled(run_id)),
            ):
                return runner.run_one(
                    loader_cls,
                    results=upstreams,
                    sources=self._sources,
                    params_by_role=self._params_by_role,
                )

        def _settle_loader(fut: _cf.Future[Any], role: str) -> None:
            nonlocal loader_failed, any_failed, cancelled, loader_results
            loader_cls, tid = by_role[role]
            settle_spec: Any = loader_cls.__loader_spec__  # type: ignore[attr-defined]
            resumed = tid in self._resumed_task_ids
            performance = perf_by_role[role]
            loader_terminal.add(role)
            try:
                produced = fut.result()
            except IndicatorAbortedError:
                # Cancelled mid-loader, exited at a block boundary. The task
                # lands `cancelled`, the rest are cancelled with it, and the run
                # aggregates to cancelled. Not a failure — no envelope, no
                # incident, and `failed_roles` stays empty so nothing is
                # reported as having broken.
                cancelled = True
                if not resumed:
                    self._complete(tid, "cancelled", performance=performance.snapshot())
            except DatabaseInvalidatedError as exc:
                # FAIL-STOP. Unlike an ordinary loader failure below, nothing
                # downstream can run: the project database is dead, so every
                # remaining loader would fail identically on the same dead
                # connection and bury the one root cause under N copies of its
                # consequences. Stop scheduling; in-flight work drains.
                loader_failed = True
                any_failed = True
                self._db_invalidated = True
                failed_roles.add(role)
                failure = self._envelope(
                    exc,
                    component=f"loader.{settle_spec.integration_role}",
                    operation="execute",
                    role="invalidation_root",
                )
                if not resumed:
                    self._complete(
                        tid,
                        "failed",
                        error=failure.technical_summary,
                        failure=failure,
                        performance=performance.snapshot(),
                    )
            except Exception as exc:
                # Independent loaders elsewhere in the graph may still be
                # runnable. Their own ``blocking`` check decides whether they
                # skip, which is why this does not stop scheduling.
                loader_failed = True
                any_failed = True
                failed_roles.add(role)
                failure = self._envelope(
                    exc,
                    component=f"loader.{settle_spec.integration_role}",
                    operation="execute",
                )
                if not resumed:
                    self._complete(
                        tid,
                        "failed",
                        error=str(exc),
                        failure=failure,
                        performance=performance.snapshot(),
                    )
            else:
                loader_results[role] = produced[role]
                if not resumed:
                    self._complete(
                        tid,
                        "succeeded",
                        ingestion_run_id=produced[role].ingestion_run_id,
                        performance=performance.snapshot(),
                    )
            finally:
                # ALWAYS release the node, including on failure: graphlib only
                # hands out a generation's dependents once every predecessor is
                # marked done, so skipping this on the failure path would leave
                # the sorter permanently active with nothing able to run.
                loader_sorter.done(role)

        with _cf.ThreadPoolExecutor(
            max_workers=loader_max, thread_name_prefix="loader"
        ) as loader_pool:
            while loader_sorter.is_active() or loader_ready or loader_in_flight:
                if cancelled or self._is_cancelled(run_id):
                    # ``cancelled`` may already be set by a loader that aborted
                    # mid-flight; do not schedule another generation behind it.
                    cancelled = True
                    break
                if self._db_invalidated:
                    # Stop SCHEDULING but fall through to the drain rather than
                    # cancelling in-flight futures: they are executing native
                    # work and holding their own transactions.
                    break
                loader_ready.extend(loader_sorter.get_ready())
                while loader_ready and len(loader_in_flight) < loader_max:
                    role = loader_ready.popleft()
                    loader_cls, tid = by_role[role]
                    ready_spec: Any = loader_cls.__loader_spec__  # type: ignore[attr-defined]
                    resumed = tid in self._resumed_task_ids
                    blocking = set(ready_spec.upstream_loaders) & failed_roles
                    if blocking:
                        # An upstream this loader depends on failed on this
                        # attempt — it cannot (re-)run, so its in-memory result
                        # is unavailable and its own downstreams must block too.
                        loader_failed = True
                        any_failed = True
                        failed_roles.add(role)
                        loader_terminal.add(role)
                        if not resumed:
                            self._complete(
                                tid,
                                "skipped",
                                error=f"upstream task failed: {sorted(blocking)}",
                            )
                        loader_sorter.done(role)
                        continue
                    if not resumed:
                        self._transition_ready(tid)
                        self._mark_running(tid)
                    performance = TaskPerformanceRecorder()
                    performance.sample_memory("start")
                    perf_by_role[role] = performance
                    # Snapshot is final for THIS loader: every in-plan upstream
                    # is already terminal (the sorter released it), so a later
                    # merge for an unrelated role cannot change what it reads.
                    loader_in_flight[
                        loader_pool.submit(
                            _run_loader, loader_cls, dict(loader_results), performance
                        )
                    ] = role
                if not loader_in_flight:
                    # Nothing running and nothing queued. That is the end of the
                    # graph only if the sorter agrees: a whole generation can
                    # resolve WITHOUT dispatching when every role in it was
                    # skipped by a failed upstream, and ``done`` has just
                    # released that generation's dependents.
                    if not loader_ready and not loader_sorter.is_active():
                        break
                    continue
                settled, _ = _cf.wait(
                    set(loader_in_flight), return_when=_cf.FIRST_COMPLETED
                )
                for fut in settled:
                    _settle_loader(fut, loader_in_flight.pop(fut))
                # Acquisition overlap: once the region result exists (every
                # fetch loader's only prerequisite — it supplies the AOI bbox),
                # warm the remaining loaders' source caches concurrently while
                # the chain proceeds. Turin measured serial downloads of 74.6 s
                # (OSM) + ~20 s (population) + 7 s (GTFS); prefetching hides the
                # smaller two under the largest. Each fetch path is single-flight
                # (artifact-cache lease / fetcher lock), so a loader arriving
                # mid-download joins it.
                if (
                    prefetch_pool is None
                    and "region" in loader_results
                    and not self._force_refresh
                    and self._source_update_mode == "use_available"
                ):
                    prefetch_pool = self._start_source_prefetch(
                        run_id,
                        [
                            c
                            for r, (c, _t) in by_role.items()
                            if r not in loader_terminal
                        ],
                        loader_results,
                    )

            # Drain: submitted loaders are all actively running (submission is
            # capacity-bounded), so let them finish and record their outcomes.
            for fut, role in list(loader_in_flight.items()):
                _settle_loader(fut, role)
            loader_in_flight.clear()

        if cancelled:
            self._cancel_remaining(
                _remaining_loader_tids() + list(plan.indicator_task_ids)
            )
        elif self._db_invalidated:
            self._cancel_remaining(
                _remaining_loader_tids(),
                error=(
                    "project database invalidated by a fatal error; "
                    "remaining loaders not attempted"
                ),
                terminal_status="skipped",
            )

        if prefetch_pool is not None:
            # Bounded: every fetch carries its own HTTP timeout, and a loader
            # that needed a prefetched source has already joined its flight.
            # Cancel queued work; wait out in-flight downloads so process exit
            # never abandons a half-staged cache build.
            prefetch_pool.shutdown(wait=True, cancel_futures=True)

        if cancelled:
            return "cancelled"
        if loader_failed:
            # Some loader failed/was skipped. Independent loaders that ran
            # still committed their canonical rows, but every indicator
            # depends on the full loader chain (the conservative v1 task
            # edge — ``build_apply_dag`` makes each indicator depend on
            # every loader), so the indicator phase is skipped wholesale
            # and the run aggregates to ``failed``. Precise per-indicator
            # loader dependencies (so survivors compute) land with the
            # is_critical slice.
            self._cancel_remaining(
                plan.indicator_task_ids,
                error="upstream task failed; loader chain incomplete",
                terminal_status="skipped",
            )
            return "failed"

        # Build-plane publication: stream heavy layers to versioned PMTiles
        # once — CONCURRENTLY with the indicator phase. Canonical data
        # preparation is already complete here and indicators never read
        # tiles, so tile building must not delay them (measured ~20 s inline
        # on Turin). Serving-artifact failure does not invalidate canonical
        # data; the API retains its dynamic MVT fallback until the archive
        # lands and the failure is explicit in structured logs.
        #
        # Two build modes:
        # - single-run (loaders + indicators in one dispatch): build after the
        #   loader chain, keyed by this run's id — the pre-split behaviour;
        # - workflow indicator phase (no loaders here): build keyed by the
        #   data-preparation generation the workflow resolved. The workflow's
        #   data-preparation run gets ``pmtiles_enabled=False`` so its phase
        #   completes at the last loader. Per-layer ``is_file()`` inside
        #   ``materialize_pmtiles`` makes an unchanged-generation rebuild a
        #   near-no-op, so indicator-only reruns don't pay tippecanoe again.
        #
        # Split by what the layer CARRIES, not by cost. A geometry-only layer is
        # independent of the indicator phase and overlaps it as before. A layer that
        # bakes indicator values onto its features is not: the export reads
        # ``is_current = TRUE`` results, which during the overlap are still the
        # PREVIOUS run's. Baking under that overlap published tiles holding last
        # run's numbers while ``/values`` served this run's — the client then
        # classified new values and painted them onto old ones, silently wrong with
        # no error and no blank. Baked layers therefore build after the join below.
        publisher = RunArtifactPublisher(
            project_backend=self._project,
            artifact_root=self._artifact_root,
            config=self._serving,
        )
        publisher.start_overlapped(run_id=run_id, has_loaders=bool(plan.loader_classes))

        # One shared read-cache for the whole indicator phase: sibling
        # indicators resolve the same canonical projections (sample points
        # ×12, population ×18, containment edges per grouped input on the
        # Turin catalog); each shared projection is now queried once.
        from ghsci.indicators._artifact_cache import RunScopedArtifactCache
        from ghsci.indicators._ephemeral import RunScopedEphemeralResults
        from ghsci.indicators._input_cache import RunScopedInputCache

        input_cache = RunScopedInputCache()
        artifact_cache = RunScopedArtifactCache()
        # Compute intermediates (sample-grain results) are held here for the
        # phase instead of written to disk. Constructed alongside the other
        # run-scoped caches so it is released on the same `finally` — it is the
        # largest of the three, and the tile build that follows must not hold a
        # city's worth of per-sample-point values.
        ephemeral_results = RunScopedEphemeralResults()
        worker = IndicatorWorker(
            project_backend=self._project,
            project_id=self._project_id,
            config_snapshot_id=self._config_snapshot_id,
            registry=indicator_registry,
            scratch_dir=self._scratch_dir_or_raise(),
            code_version=self._code_version,
            input_cache=input_cache,
            artifact_cache=artifact_cache,
            ephemeral_results=ephemeral_results,
        )

        try:
            indicator_result_sets, indicators_failed, cancelled = (
                self._dispatch_indicators(run_id, plan, worker)
            )
        finally:
            # Release the phase's shared payloads promptly; the run must not
            # report terminal status while the tile build still writes
            # serving assets against this backend.
            input_cache.clear()
            artifact_cache.clear()
            ephemeral_results.clear()
            publisher.join_overlapped()

        # Result sets are private build records until the complete manifest is
        # known. One transaction now moves every API/export/tile reader from
        # the previous generation to this one; failure and cancellation leave
        # the previous pointer untouched.
        if not indicators_failed and not cancelled:
            self._project.indicator_result.publish_generation(
                generation_id=IndicatorResultGenerationId(run_id),
                scenario_id=self._scenario_id,
                network_mode=self._network_mode,
                config_snapshot_id=self._config_snapshot_id,
                result_set_ids=[
                    indicator_result_sets[slug]
                    for slug in sorted(indicator_result_sets)
                ],
                published_at=datetime.now(UTC),
            )

        # Value-carrying artifacts (baked tiles, results snapshots) — the
        # publisher owns the ordering rule (strictly after atomic publication).
        publisher.finish(cancelled=cancelled)
        if indicators_failed:
            any_failed = True

        # Post-success retention, both best-effort (a failed prune never
        # touches the run status — same discipline as serving artifacts):
        # result history right after its supersessions became real (the
        # publish above), stale Tier-2 artifacts only when this run exercised
        # the full loader chain — an indicator-only run touches no loader
        # artifacts, so pruning on it would read the whole tree as stale.
        if not indicators_failed and not cancelled and indicator_result_sets:
            self._prune_superseded_results()
        if not cancelled and plan.loader_classes:
            self._prune_stale_project_artifacts(accessed_before=dispatch_started)

        if cancelled:
            return "cancelled"
        if any_failed:
            # ``partial_success`` means "the loader chain completed but some
            # indicators failed". An indicator-only run has no loader phase:
            # if EVERY indicator failed it produced nothing → ``failed``.
            if not plan.loader_classes and not indicator_result_sets:
                return "failed"
            return "partial_success"
        return "succeeded"

    def _prune_superseded_results(self) -> None:
        """Drop result history no reader can reach, now that this run published.

        The publish a moment ago is the exact event that makes older sets dead
        (retention keeps the published generation, the newest succeeded set per
        (indicator, scenario, mode), and anything non-terminal — see
        ``prune_result_history``). Running it here keeps each project's result
        table at its steady-state minimum without an operator reclaim. The
        DuckDB file does not shrink on delete; it stops growing instead —
        freed blocks are reused by the next run, and the explicit reclaim
        endpoint remains the way to hand bytes back to the filesystem.
        """
        from ghsci.indicators._ephemeral import ephemeral_slugs_to_grain

        try:
            report = self._project.indicator_result.prune_result_history(
                ephemeral_slugs_to_grain=ephemeral_slugs_to_grain(), dry_run=False
            )
        except Exception:  # noqa: BLE001 - retention is fail-open
            _log.exception("post-publish result retention failed; run unaffected")
            return
        if report.superseded_sets_deleted or report.ephemeral_rows_deleted:
            _log.info(
                "post-publish retention: %d superseded set(s) (%d rows), "
                "%d legacy ephemeral row(s) removed",
                report.superseded_sets_deleted,
                report.superseded_rows_deleted,
                report.ephemeral_rows_deleted,
            )

    def _prune_stale_project_artifacts(self, *, accessed_before: datetime) -> None:
        """Reap Tier-2 artifacts of configurations this project no longer has.

        Everything the current configuration needs was built or touched after
        ``accessed_before`` (catalog hits and manifest rehydration both stamp
        access), so older artifacts under this project's root belong to
        superseded configs. Worst case of pruning wrongly is a rebuild from
        Tier-1 sources — compute, never data. No-op without an artifact root
        or a bound catalog (then nothing durable accumulated to prune).
        """
        if self._artifact_root is None:
            return
        if not self._cache_enabled or self._cache_catalog_path is None:
            return
        try:
            from ghsci.cache import artifact_cache_for
            from ghsci.cache.maintenance import prune_stale_project_artifacts

            repository = artifact_cache_for(
                str(self._cache_catalog_path.resolve())
            ).repository
            result = prune_stale_project_artifacts(
                self._artifact_root,
                repository,
                accessed_before=accessed_before,
            )
        except Exception:  # noqa: BLE001 - retention is fail-open
            _log.exception("post-run artifact retention failed; run unaffected")
            return
        if result.artifacts_removed:
            _log.info(
                "post-run artifact retention: %d stale artifact(s) removed (%d bytes)",
                result.artifacts_removed,
                result.bytes_before - result.bytes_after,
            )

    def _start_source_prefetch(
        self, run_id: RunId, remaining: list[type], loader_results: dict[str, Any]
    ) -> _cf.ThreadPoolExecutor | None:
        """Warm remaining loaders' source caches on background threads.

        A loader participates by declaring a ``prefetch_source`` classmethod
        (OSM extract, population raster, GTFS feeds). Failures here are logged
        and swallowed — the loader's own serial slot re-attempts the fetch and
        surfaces the real error with its normal handling."""
        jobs: list[tuple[str, Any, dict[str, Any], dict[str, Any]]] = []
        for cls in remaining:
            spec: Any = cls.__loader_spec__  # type: ignore[attr-defined]
            hook = getattr(cls, "prefetch_source", None)
            if not callable(hook):
                continue
            upstreams = {
                role: loader_results[role]
                for role in spec.upstream_loaders
                if role in loader_results
            }
            jobs.append(
                (
                    spec.integration_role,
                    hook,
                    dict(self._params_by_role.get(spec.integration_role, {})),
                    upstreams,
                )
            )
        if not jobs:
            return None
        pool = _cf.ThreadPoolExecutor(
            max_workers=min(3, len(jobs)), thread_name_prefix="prefetch"
        )
        for role, hook, params, upstreams in jobs:
            pool.submit(self._prefetch_one, run_id, role, hook, params, upstreams)
        return pool

    def _prefetch_one(
        self,
        run_id: RunId,
        role: str,
        hook: Any,
        params: dict[str, Any],
        upstreams: dict[str, Any],
    ) -> None:
        started = time.perf_counter()
        try:
            # The probe is a contextvar, so a pool thread starts without it.
            # Unbound, a cancelled run waited for every in-flight download:
            # dispatch shuts this pool down with ``wait=True``.
            with bind_abort_check(lambda: self._is_cancelled(run_id)):
                hook(
                    params,
                    upstreams,
                    cache_dir=self._cache_dir,
                    cache_catalog_path=self._cache_catalog_path,
                    cache_enabled=self._cache_enabled,
                    force_refresh=False,
                )
        except IndicatorAbortedError:
            return
        except Exception:
            _log.info(
                "source prefetch for %r failed; the loader will fetch and "
                "surface any real error",
                role,
                exc_info=True,
            )
        else:
            _log.info(
                "source prefetch finished",
                extra={
                    "event": "source_prefetch",
                    "component": "orchestrator",
                    "loader_role": role,
                    "duration_seconds": round(time.perf_counter() - started, 3),
                },
            )

    @staticmethod
    def _planned_indicator_edges(plan: ApplyDagPlan) -> dict[str, list[str]]:
        """The indicator graph, taken from the plan's own dependency edges.

        Deliberately NOT ``result_dependency_slugs(slug)``, which this used to
        call. That is a lookup against the *live* registry, so the scheduler
        answered "what depends on what" with today's code rather than with the
        graph the run was planned from — while ``depends_on_task_ids``, written
        at plan time and persisted, was never read back (ADR 0003 D5).

        These are the same edge values that ``bulk_insert_tasks`` wrote, so this
        is the planned graph in both the fresh and the resumed case. Reading
        them back from the database instead would be stricter still, but
        ``OrchestrationProgressBackend.task`` is a write-only port on purpose —
        the worker runs this orchestrator against an in-memory stand-in with no
        global database to query. Recomputing the frontier from stored rows is
        P6's recovery work, where the reader exists.

        Only indicator-to-indicator edges are returned. A task's dependency list
        also names every loader task, but the loader phase has finished by the
        time this runs, so those would be constraints on nodes the sorter does
        not contain.
        """

        rows = [t for t in plan.tasks if t.kind == "indicator_compute"]
        slug_by_id = {str(row.id): row.node_ref for row in rows}
        return {
            row.node_ref: sorted(
                slug_by_id[str(dep)]
                for dep in row.depends_on_task_ids
                if str(dep) in slug_by_id
            )
            for row in rows
        }

    def _dispatch_indicators(
        self, run_id: RunId, plan: ApplyDagPlan, worker: IndicatorWorker
    ) -> tuple[dict[str, IndicatorResultSetId], bool, bool]:
        """Indicator phase: ready-set scheduling over a bounded thread pool.

        Returns ``(succeeded_sets_by_slug, any_failed, cancelled)``. The exact
        result-set identities are the immutable generation manifest; counting
        successes alone is insufficient for atomic publication.

        - **Ordering**: ``graphlib.TopologicalSorter`` releases a slug only when
          every ``IndicatorResultInput`` dependency scheduled in this run is
          terminal — so a consumer's ``unavailable_upstreams`` snapshot at
          submission is final for its own dependencies, and independent slugs
          run concurrently (up to ``indicator_max_workers``).
        - **Threading model**: worker threads run ONLY ``worker.run_indicator``
          (the project backend is a per-thread-cursor ``ThreadSafeConnection``;
          statements serialize, kernels parallelize). Every task-row transition
          + SSE publish stays on this dispatch thread.
        - **Failure cascade**: a failed/skipped slug blocks its dependents
          (required AND optional edges — scheduled-and-failed is an incident,
          not the "absent" case optionality models). Disabled deps do NOT block
          (the planner schedules optional consumers for the absent-fallback);
          they are enforced by the resolver's ``unavailable_upstreams``.
        - **Cancellation**: polled between scheduling steps (the per-task
          boundary, same budget as sequential dispatch). In-flight kernels
          finish and their outcomes are recorded truthfully; never-submitted
          tasks transition to ``cancelled``.
        """
        tid_by_slug = dict(
            zip(plan.indicator_slugs, plan.indicator_task_ids, strict=True)
        )

        planned_edges = self._planned_indicator_edges(plan)
        sorter: graphlib.TopologicalSorter[str] = graphlib.TopologicalSorter()
        for slug, dependencies in planned_edges.items():
            sorter.add(slug, *dependencies)
        sorter.prepare()

        max_workers = max(
            1, min(self._indicator_max_workers, len(plan.indicator_slugs) or 1)
        )

        succeeded: dict[str, IndicatorResultSetId] = {}
        any_failed = False
        cancelled = False
        failed_slugs: set[str] = set()
        terminal: set[str] = set()
        ready: deque[str] = deque()
        in_flight: dict[_cf.Future[Any], str] = {}
        performance_by_slug: dict[str, TaskPerformanceRecorder] = {}

        def _run_measured(
            slug: str,
            tid: TaskId,
            unavailable: set[str],
            performance: TaskPerformanceRecorder,
        ) -> Any:
            with (
                bind_task_performance(performance),
                # Cooperative cancellation INSIDE the kernel: in-flight
                # futures drain rather than being yanked (they hold the
                # serialization lock and run native work), so a minutes-long
                # kernel checks this probe at block granularity and exits as
                # IndicatorAbortedError instead of pinning a cancelled run.
                bind_abort_check(lambda: self._is_cancelled(run_id)),
            ):
                return worker.run_indicator(
                    slug,
                    task_id=tid,
                    scenario_id=self._scenario_id,
                    network_mode=self._network_mode,
                    parameters_json=self._params_by_slug.get(slug),
                    unavailable_upstreams=unavailable,
                    methodology=self._methodology,
                )

        def _settle(fut: _cf.Future[Any], slug: str) -> None:
            """Record one finished future's outcome (dispatch thread only)."""
            nonlocal any_failed, cancelled
            try:
                rs = fut.result()
                self._complete(
                    tid_by_slug[slug],
                    "succeeded",
                    indicator_result_set_id=rs.id,
                    performance=performance_by_slug[slug].snapshot(),
                )
                succeeded[slug] = rs.id
            except DatabaseInvalidatedError as exc:
                any_failed = True
                failed_slugs.add(slug)
                # Three-way, so exactly ONE fatal exists per run while every
                # genuinely failed task still gets a record. The first task to
                # hit the invalidation is the root; later in-flight tasks are
                # hitting the SAME dead connection, so they are consequences —
                # filing them as fatals too would leave the run with several
                # equally-plausible root causes.
                role: FailureRole = (
                    "invalidation_consequence"
                    if self._db_invalidated
                    else "invalidation_root"
                )
                self._db_invalidated = True
                failure = self._envelope(
                    exc,
                    component=f"indicator.{slug}",
                    operation="compute",
                    role=role,
                )
                self._complete(
                    tid_by_slug[slug],
                    "failed",
                    error=failure.technical_summary,
                    failure=failure,
                    performance=performance_by_slug[slug].snapshot(),
                )
            except IndicatorAbortedError:
                # The run was cancelled while this kernel was mid-computation
                # and it exited at a block boundary. Not a failure: no
                # envelope, no incident, no failed_slugs entry — the task
                # lands "cancelled", exactly like the tasks that never
                # started. Set the run-level flag HERE, not via the loop's
                # next-pass poll: when the aborted kernel is the LAST
                # outstanding task (the common case — users cancel during the
                # long tail), the while-condition goes false the moment this
                # settles and the loop-top cancellation check is never
                # reached, which would aggregate the run "succeeded" with a
                # cancelled task inside it.
                cancelled = True
                self._complete(
                    tid_by_slug[slug],
                    "cancelled",
                    performance=performance_by_slug[slug].snapshot(),
                )
            except Exception as exc:  # noqa: BLE001 — task-scoped failure
                any_failed = True
                failed_slugs.add(slug)
                failure = self._envelope(
                    exc, component=f"indicator.{slug}", operation="compute"
                )
                self._complete(
                    tid_by_slug[slug],
                    "failed",
                    error=str(exc),
                    failure=failure,
                    performance=performance_by_slug[slug].snapshot(),
                )
            terminal.add(slug)
            sorter.done(slug)

        with _cf.ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="indicator"
        ) as pool:
            while sorter.is_active() or ready or in_flight:
                if self._is_cancelled(run_id):
                    cancelled = True
                    break
                if self._db_invalidated:
                    # Stop SCHEDULING, but fall through to the drain below
                    # rather than cancelling in-flight futures: they hold the
                    # serialization lock and are executing native work, so
                    # yanking them is both impossible and unsafe. They settle
                    # normally and classify as consequences.
                    break
                ready.extend(sorter.get_ready())
                while ready and len(in_flight) < max_workers:
                    slug = ready.popleft()
                    if slug in self._completed_task_keys:
                        task = self._global.task.get(tid_by_slug[slug])
                        if task.indicator_result_set_id is None:
                            raise OrchestrationInvariantError(
                                "completed indicator task has no succeeded result set: "
                                f"{slug} ({tid_by_slug[slug]})"
                            )
                        resumed = self._project.indicator_result.get_result_set(
                            task.indicator_result_set_id
                        )
                        if (
                            resumed.status != "succeeded"
                            or resumed.indicator_slug != slug
                            or resumed.scenario_id != self._scenario_id
                            or resumed.network_mode != self._network_mode
                        ):
                            raise OrchestrationInvariantError(
                                "completed indicator task references an incompatible "
                                f"result set: {slug} ({resumed.id})"
                            )
                        succeeded[slug] = resumed.id
                        terminal.add(slug)
                        sorter.done(slug)
                        continue
                    # The planned graph, not the live registry — the same
                    # source the sorter was built from. Asking the registry
                    # here could skip a slug whose edge does not exist in
                    # this run's plan, or run one whose edge does.
                    blocking = set(planned_edges.get(slug, ())) & failed_slugs
                    if blocking:
                        any_failed = True
                        failed_slugs.add(slug)
                        terminal.add(slug)
                        self._complete(
                            tid_by_slug[slug],
                            "skipped",
                            error=(f"upstream indicator failed: {sorted(blocking)}"),
                        )
                        sorter.done(slug)
                        continue
                    tid = tid_by_slug[slug]
                    self._transition_ready(tid)
                    self._mark_running(tid)
                    # Snapshot is final for THIS slug: all its in-run deps are
                    # already terminal (the sorter released it), so later
                    # failures of unrelated slugs can't affect it.
                    unavailable = set(self._disabled_slugs | failed_slugs)
                    performance = TaskPerformanceRecorder()
                    performance.sample_memory("start")
                    performance_by_slug[slug] = performance
                    in_flight[
                        pool.submit(
                            _run_measured,
                            slug,
                            tid,
                            unavailable,
                            performance,
                        )
                    ] = slug
                if not in_flight:
                    # Nothing running and nothing queued. That is the end of the
                    # graph only if the sorter agrees: a whole generation can
                    # resolve WITHOUT dispatching — every slug in it already
                    # completed on a previous attempt (``completed_task_keys``)
                    # or was skipped by a failed upstream — and ``sorter.done``
                    # has just released that generation's dependents. Reading
                    # the empty deque as "finished" left those dependents
                    # unscheduled and their task rows non-terminal while the run
                    # still aggregated to succeeded.
                    if not ready and not sorter.is_active():
                        break
                    continue
                done, _ = _cf.wait(set(in_flight), return_when=_cf.FIRST_COMPLETED)
                for fut in done:
                    _settle(fut, in_flight.pop(fut))

            # Drain: submitted kernels are all actively running (submission is
            # capacity-bounded), so let them finish and record their outcomes.
            for fut, slug in list(in_flight.items()):
                _settle(fut, slug)
            in_flight.clear()

        if cancelled:
            self._cancel_remaining(
                [
                    tid_by_slug[slug]
                    for slug in plan.indicator_slugs
                    if slug not in terminal
                ]
            )
        elif self._db_invalidated:
            # Never-scheduled tasks are `skipped` with NO incident: they are an
            # effect of the fatal, not failures in their own right, and filing
            # incidents for them would bury the root cause again by a different
            # route.
            self._cancel_remaining(
                [
                    tid_by_slug[slug]
                    for slug in plan.indicator_slugs
                    if slug not in terminal
                ],
                error=(
                    "project database invalidated by a fatal error; "
                    "remaining indicators not attempted"
                ),
                terminal_status="skipped",
            )
        return succeeded, any_failed, cancelled

    # ---- failure capture --------------------------------------------

    def _envelope(
        self,
        exc: BaseException,
        *,
        component: str,
        operation: str,
        role: FailureRole = "default",
    ) -> FailureEnvelope:
        """Build the envelope while the exception is still live.

        By the time a failure reaches ``_complete`` as ``str(exc)`` the type, the
        stable error code, the cause chain and the traceback are all gone — so
        this cannot be deferred to the completion call.
        """
        return self._envelope_factory.from_exception(
            exc, component=component, operation=operation, role=role
        )

    def _notify_database_invalidated(self) -> None:
        """Evict the poisoned cached handle, after finalization.

        Deliberately last: doing it mid-flight would pull the connection out from
        under an indicator future that still holds the serialization lock. A
        callback failure is logged and never replaces the fatal being reported.
        """
        if self._on_project_database_invalidated is None:
            return
        try:
            self._on_project_database_invalidated()
        except Exception:  # noqa: BLE001
            _log.exception("project-database eviction callback failed")

    # ---- helpers that emit SSE events on transitions ----------------

    def _is_cancelled(self, run_id: RunId) -> bool:
        return self._bus is not None and self._bus.is_cancelled(run_id)

    def _publish_run_status(self, run_id: RunId, status: RunStatus) -> None:
        publish_run_status(self._bus, run_id, status)

    def _cleanup_terminal_paths(self) -> None:
        """Unlink every path in ``cleanup_paths_on_terminal`` once
        the run reaches a terminal status (succeeded, failed,
        cancelled, partial_success). Best-effort: failures are
        logged but don't propagate (the run row is already
        durable). Codex M6 review #16 caught the staged-source
        leak that this closes."""
        for path in self._cleanup_paths_on_terminal:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                _log.debug("post-terminal cleanup of %s failed", path, exc_info=True)

    def _emit_lineage(self, event_type: RunState, run_id: RunId) -> None:
        """Emit a run-level OpenLineage event. Lineage is
        observability — emit failures (slow disk, transient network
        error from a future HTTP transport) must NOT propagate up
        and crash the orchestrator. The run row's terminal status is
        already persisted by the time we reach the terminal emit; a
        START emit failure is recoverable via reconciliation."""
        try:
            self._lineage.emit(
                make_run_event(
                    event_type=event_type,
                    run_id=run_id,
                    project_id=self._project_id,
                    config_snapshot_id=self._config_snapshot_id,
                    scenario_id=self._scenario_id,
                    code_version=self._code_version,
                    trace_context=self._trace_context,
                )
            )
        except Exception:
            _log.exception(
                "lineage emit failed (event_type=%s, run_id=%s); "
                "continuing — orchestrator state is unaffected",
                event_type,
                run_id,
            )

    def _publish_task(self, task_row: Any) -> None:
        publish_task_transition(self._bus, task_row)

    def _transition_ready(self, tid: TaskId) -> None:
        # The extra ``get`` after ``transition_ready`` costs one round
        # trip per task (≤30 per run). Acceptable at v1 scale; when
        # the parallel-pool dispatcher in slice 5 fans tasks out
        # in batches, we'll swap ``transition_ready`` for a variant
        # that returns the updated rows so SSE events fire from the
        # write itself.
        self._global.task.transition_ready([tid])
        self._publish_task(self._global.task.get(tid))

    def _mark_running(self, tid: TaskId) -> None:
        row = self._global.task.mark_task_running(tid, started_at=datetime.now(UTC))
        self._publish_task(row)

    def _complete(
        self,
        tid: TaskId,
        status: Any,
        *,
        ingestion_run_id: Any = None,
        indicator_result_set_id: Any = None,
        error: str | None = None,
        failure: FailureEnvelope | None = None,
        performance: TaskPerformanceMetrics | None = None,
    ) -> None:
        if status == "failed" and failure is None:
            # Raised, not asserted: `python -O` strips assertions, and an
            # invariant that silently disappears in production is worse than no
            # invariant. This is what stops a NEW failure path being added that
            # quietly skips incident creation — the envelope must be built at
            # the `except` site, where the exception is still live.
            raise OrchestrationInvariantError(
                "a task marked 'failed' must carry a FailureEnvelope",
                context={"task_id": str(tid)},
            )
        if failure is not None:
            self._failure_envelopes.append(failure)
            # ONE transaction for the incident and the terminal state. Composing
            # them here as two calls would let a crash in between leave a failed
            # task nobody can explain, or an incident whose run still looks in
            # flight — which is the whole reason this is a backend port rather
            # than two orchestrator calls.
            row = self._global.complete_task_with_incident(
                tid,
                failure=failure,
                status=status,
                completed_at=datetime.now(UTC),
                ingestion_run_id=ingestion_run_id,
                indicator_result_set_id=indicator_result_set_id,
                error=error,
                performance_json=performance,
            )
        else:
            row = self._global.task.complete_task(
                tid,
                status=status,
                completed_at=datetime.now(UTC),
                ingestion_run_id=ingestion_run_id,
                indicator_result_set_id=indicator_result_set_id,
                error=error,
                performance_json=performance,
            )
        # Record only genuine failures (the exceptions), not cascade "skipped"
        # tasks — those are effects, not the reason. Feeds ``_failure_summary``.
        if status == "failed" and error:
            self._failures.append((row.node_ref, error))
        self._publish_task(row)

    def _failure_summary(self) -> str | None:
        """A concise, human-readable reason a run ended failed/partial: the first
        failed task's ``node_ref`` + message, plus a count of any others. Stored
        as ``run.error`` (→ ``last_run.error`` → the Explore "Build failed" line)
        so the failure is evident without drilling into per-task errors."""
        if not self._failures:
            return None
        node_ref, raw = self._failures[0]
        msg = (raw.strip().splitlines()[0] if raw and raw.strip() else "failed")[:300]
        summary = f"{node_ref}: {msg}"
        extra = len(self._failures) - 1
        if extra > 0:
            summary += f" (+{extra} more task{'s' if extra != 1 else ''} failed)"
        return summary

    def _cancel_remaining(
        self,
        task_ids: list[TaskId],
        *,
        error: str | None = None,
        terminal_status: str = "cancelled",
    ) -> None:
        """Mark ``task_ids`` cancelled (default) or skipped (used
        when an upstream failure cascades). Each transition emits
        a task_status event so SSE consumers see the cascade.

        Resumed tasks are exempt: their rows are durably succeeded from a
        previous attempt, and a cascade on THIS attempt says nothing about
        work that already completed."""
        for tid in task_ids:
            if tid in self._resumed_task_ids:
                continue
            self._complete(
                tid,
                terminal_status,
                error=error or f"run {terminal_status}",
            )
