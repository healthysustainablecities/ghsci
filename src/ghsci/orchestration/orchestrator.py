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
   ``partial_success`` (some indicators or optional loaders failed but the
   required loaders completed), or ``failed`` (a required loader failed/was
   skipped). Loader failures are dependency-aware: a failed loader only skips
   its transitive dependents (by ``upstream_loaders``), so an independent
   loader failure no longer skips unrelated ready siblings. A failed
   optional upstream (``optional_upstream_loaders``) blocks nothing: it is
   absent from the results, and its dependant runs without it. Because every
   indicator still
   depends on the full loader chain (conservative v1 task edge), any
   required loader failure skips the whole indicator phase.

Deferred (per ``12_ORCHESTRATION.md`` and the M6 slice plan):
- Duplicate-run guard at task dispatch / resume-after-failure (slice 4)
- Per-task ``is_critical`` (slice 4 alongside resume drills)
"""

from __future__ import annotations

import concurrent.futures as _cf
import graphlib
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from ghsci._abort import IndicatorAbortedError, bind_abort_check
from ghsci._code_identity import software_versions
from ghsci._ndvi_overlap import bind_ndvi_work
from ghsci.cache.sources import source_catalog_for
from ghsci.diagnostics import FailureEnvelopeFactory, FailureRole
from ghsci.domain import SourceUpdateMode
from ghsci.indicators import indicator_registry
from ghsci.indicators.worker import IndicatorWorker
from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders._download import bind_download_progress
from ghsci.loaders.dag import upstream_roles
from ghsci.loaders.pins import pinned_sources_for
from ghsci.loaders.types import ResolvedSource
from ghsci.principal import current_principal, set_request_principal
from ghsci.settings.green_space import EARTH_ENGINE_METHODS

if TYPE_CHECKING:
    pass

from ghsci.orchestration.dag import (
    ApplyDagPlan,
    build_apply_dag,
)
from ghsci.orchestration.events import CancellationSignal
from ghsci.orchestration.lineage import (
    LineageEmitter,
    NullLineageEmitter,
    RunState,
    event_type_for_status,
    input_datasets,
    lineage_producer,
    make_run_event,
    output_datasets,
)
from ghsci.orchestration.preload import preload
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
        indicator_max_workers: int = 1,
        scenario_id: ScenarioId | None = None,
        network_mode: str | None = None,
        methodology: str = "legacy_v0",
        created_by: str = "api",
        trace_context: str | None = None,
        event_bus: CancellationSignal | None = None,
        lineage_emitter: LineageEmitter | None = None,
        cleanup_paths_on_terminal: list[Path] | None = None,
        force_refresh: bool = False,
        source_update_mode: SourceUpdateMode = "use_available",
        serving: ServingArtifactConfig | None = None,
        envelope_factory: FailureEnvelopeFactory | None = None,
        on_project_database_invalidated: Callable[[], None] | None = None,
        completed_task_keys: set[str] | None = None,
        failed_indicators: Mapping[str, str] | None = None,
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
        self._failed_indicators = dict(failed_indicators or {})
        """Indicators that failed on a previous attempt of this run, with the reason.
        They stay failed: the results may already be published without them, and what
        a run published cannot change."""
        self._resumed_task_ids: set[TaskId] = set()
        """Task ids of ``_completed_task_keys``, resolved once the plan exists.
        The single filter every terminal write path checks."""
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
        # Indicator-phase thread-pool width (``deployment.executor.
        # indicator_workers`` in production; 1 = sequential). Kernels run
        # concurrently; project-DB statements stay serialized by
        # ``ThreadSafeConnection``, and the ready-set scheduler only submits a
        # slug once every ``IndicatorResultInput`` dependency is terminal.
        self._indicator_max_workers = max(1, indicator_max_workers)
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
        # orchestrator without cancellation flags; production
        # callers (FastAPI handler) always supply one.
        self._bus = event_bus
        # ``None`` falls through to a no-op emitter so the dispatch
        # path is branch-free; production wires File/HTTP emitter via
        # ``app.state.lineage_emitter``.
        self._lineage: LineageEmitter = lineage_emitter or NullLineageEmitter()
        self._software: dict[str, str] | None = None
        """What this run computes with (``software_versions``), read once: every
        result set records it and every lineage event names it."""
        self._lineage_result_sets: dict[str, Any] = {}
        """slug -> the result set this run computed or reused, for the terminal
        lineage event's output datasets."""
        # Files to unlink in the terminal handler regardless of run
        # outcome. Codex M6 review #16: the API's staged source
        # copies were leaking on the OWNER path (successful applies)
        # because cleanup only fired on replay / 409 exits. Now the
        # orchestrator owns the file's lifetime: stage handed in
        # here, unlinked just before the run is marked terminal.
        self._cleanup_paths_on_terminal: list[Path] = list(
            cleanup_paths_on_terminal or []
        )

    def prepare(self, run_row: RunRow | None = None) -> RunRow:
        """Build + persist the DAG, transition the run row to
        ``running``. Returns the (now-running) run row.

        ``run_row`` (default ``None``) is a run the caller already
        holds: a workflow phase passes its own phase run, and the
        worker the row it was launched with. Tests and the
        synchronous ``run()`` helper let the orchestrator open its
        own run for ergonomics.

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
        # ``pending`` until process-restart reconciliation ends it.
        # Codex M6 reviews #6 (mkdir) and #7
        # (DAG/task persistence) flagged narrower variants of this
        # invariant; the unified guard closes both.
        try:
            plan = build_apply_dag(
                run_id=run_row.id,
                loader_classes=self._loader_classes,
                indicator_slugs=self._indicator_slugs,
                downloads_source=self._downloads_source,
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
        self._run_kind = run_row.kind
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
        # would stay ``running`` until startup reconciliation
        # cleaned it up. We catch any unexpected exception, mark the run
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

        Delegates the shared best-effort sequence (``complete_run`` with retry-as-
        failed → emit lineage → clear cancellation) to
        :func:`finalize_run` — the single source the worker supervisor and the API
        run-launcher also use, so the run-end sequence can't drift. The
        orchestrator-specific extras (staged-path cleanup before it, returning the
        row after) stay here."""
        # BEFORE the run turns terminal: a client polling the run takes a terminal
        # status as "done" and may look for the staged copies straight away. Every
        # task has settled by now (the dispatch-crash exit included), so nothing
        # reads them any more.
        self._cleanup_terminal_paths()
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
        around each kernel invocation (``ghsci._abort``),
        and the accessibility block iterators poll it between blocks —
        an in-flight minutes-long kernel exits as ``cancelled`` at its
        next block boundary instead of draining to completion. Short
        tasks keep the original boundary-only behaviour."""
        loader_failed = False
        any_failed = False
        cancelled = False
        # Access-time cutoff for the post-run artifact retention: every Tier-2
        # artifact the current configuration needs is built or touched after
        # this stamp (source downloads included — they start inside this dispatch).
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
        if plan.download_task_ids:
            # The download threads run beside this thread's loader chain: what
            # either imports is imported now, before the first one starts.
            preload("data_preparation")
        download_pool = (
            _cf.ThreadPoolExecutor(
                max_workers=min(3, len(plan.download_task_ids)),
                thread_name_prefix="download",
                initializer=set_request_principal,
                initargs=(current_principal(),),
            )
            if plan.download_task_ids
            else None
        )
        downloads: dict[str, _cf.Future[str]] = {}
        pending = {
            cls.__loader_spec__.integration_role: (cls, tid)  # type: ignore[attr-defined]
            for cls, tid in zip(plan.loader_classes, plan.loader_task_ids, strict=True)
        }
        # Only reviewed, non-EE roles may borrow the writer while the annual
        # image is in flight. Unknown loaders retain their serial behaviour.
        local = {"gtfs", "osm", "network", "open_space", "poi", "raster_grid"}
        overlap = (
            "ndvi_year" in pending
            and self._params_by_role.get("ndvi_year", {}).get("method")
            in EARTH_ENGINE_METHODS
            and not local.isdisjoint(pending)
        )
        planned = set(pending)
        # Water is only one part of optional heat. Its other inputs need the
        # composites, but the shared archive can travel while they are built.
        water: _cf.Future[dict[str, int]] | None = None
        stop_water = threading.Event()
        heat_inputs = (
            set(pending["urban_heat"][0].__loader_spec__.upstream_loaders)  # type: ignore[attr-defined]
            if "urban_heat" in pending
            else set()
        )

        def ready(role: str) -> bool:
            spec = pending[role][0].__loader_spec__  # type: ignore[attr-defined]
            return all(r in loader_results for r in upstream_roles(spec, planned))

        class WriterStopped(Exception):
            """A local task already recorded the fatal database error."""

        def advance_local() -> bool:
            role = next((r for r in pending if r in local and ready(r)), None)
            if role is None:
                return False
            dispatch_loader(role)
            if self._db_invalidated:
                raise WriterStopped
            if cancelled:
                raise IndicatorAbortedError
            return True

        def dispatch_loader(role: str) -> None:
            nonlocal cancelled, loader_failed, any_failed
            cls, tid = pending.pop(role)
            # Acquisition overlap: every source download is its own task and
            # starts as soon as its loader's upstreams exist (the study area,
            # which supplies the bbox), all at once, while the loader chain
            # proceeds serially. Turin measured serial downloads of 74.6 s
            # (OSM) + ~20 s (population) + 7 s (GTFS); running them together
            # hides the smaller two under the largest. Only fetching runs on
            # threads; transformation stays serial and single-writer.
            if download_pool is not None:
                self._start_downloads(
                    run_id, plan, loader_results, downloads, download_pool
                )

            spec: Any = cls.__loader_spec__  # type: ignore[attr-defined]
            # A relaunched phase keeps succeeded task rows. A resumed loader
            # still runs through its idempotent/cache-aware adapter to rebuild
            # the in-memory result map downstream loaders need, but its durable
            # row is immutable: no dispatch outcome on THIS attempt — skip,
            # failure, cancellation — may rewrite work that already completed.
            resumed = tid in self._resumed_task_ids

            blocking = set(spec.upstream_loaders) & failed_roles
            if blocking:
                # An upstream this loader depends on failed on this attempt —
                # it cannot (re-)run, so its in-memory result is unavailable
                # and its own downstreams must block too. It fails the run only
                # if it is itself required, as a loader's own failure does: an
                # optional loader behind an optional one that could not be reached
                # (green space behind its imagery layer) leaves the run partial.
                loader_failed = loader_failed or spec.required
                any_failed = True
                failed_roles.add(spec.integration_role)
                if not resumed:
                    self._complete(
                        tid,
                        "skipped",
                        error=f"upstream task failed: {sorted(blocking)}",
                    )
                return

            download = downloads.get(spec.integration_role)
            outcome = download.result() if download is not None else "succeeded"
            if outcome == "cancelled":
                cancelled = True
                self._cancel_remaining([tid])
                return
            if outcome == "failed":
                # The download step carries the failure; the loader that
                # needed it is skipped like any other blocked loader.
                loader_failed = True
                any_failed = True
                failed_roles.add(spec.integration_role)
                if not resumed:
                    self._complete(
                        tid, "skipped", error="upstream task failed: source download"
                    )
                return

            if not resumed:
                self._transition_ready(tid)
                self._mark_running(tid)
            performance = TaskPerformanceRecorder()
            performance.sample_memory("start")
            try:
                with (
                    bind_task_performance(performance),
                    bind_ndvi_work(
                        advance_local if overlap and role == "ndvi_year" else None
                    ),
                    # The same cooperative cancellation the indicator path
                    # binds, for the same reason and against a worse case. The
                    # poll above only runs BETWEEN loaders, so a cancel landing
                    # inside one waited for that loader to finish: a metro-scale
                    # population grid materialises hundreds of thousands of
                    # cells in a single task, and Cancel did nothing at all for
                    # its whole duration while still reporting success.
                    #
                    # Binding is half of it — `raise_if_aborted` is a no-op
                    # unless something is bound, so the loaders that poll it
                    # were polling nothing.
                    bind_abort_check(lambda: self._is_cancelled(run_id)),
                    bind_download_progress(self._download_reporter(tid)),
                ):
                    if role == "urban_heat" and water is not None:
                        # Keep failures local to optional heat. The runner still
                        # resolves and pins the actual cache generation it reads.
                        for key, count in water.result().items():
                            performance.increment(key, count)
                    completed = runner.run_one(
                        cls,
                        results=loader_results.copy(),
                        sources=self._sources,
                        params_by_role=self._params_by_role,
                    )
                # Other roles may have completed during this request.
                result = completed[role]
                loader_results[role] = result
                if not resumed:
                    self._complete(
                        tid,
                        "succeeded",
                        ingestion_run_id=result.ingestion_run_id,
                        performance=performance.snapshot(),
                    )
            except IndicatorAbortedError:
                # Cancelled mid-loader, exited at a block boundary. Settled
                # exactly like the between-loader poll above: the task lands
                # `cancelled`, the rest are cancelled with it, and the run
                # aggregates to cancelled. Not a failure — no envelope, no
                # incident, and `failed_roles` stays empty so nothing is
                # reported as having broken.
                cancelled = True
                if not resumed:
                    self._complete(tid, "cancelled", performance=performance.snapshot())
            except WriterStopped:
                self._cancel_remaining(
                    [tid],
                    terminal_status="skipped",
                    error="project database invalidated",
                )
            except DatabaseInvalidatedError as exc:
                # FAIL-STOP. Unlike an ordinary loader failure below, nothing
                # downstream can run: the project database is dead, so every
                # remaining loader would fail identically on the same dead
                # connection and bury the one root cause under N copies of its
                # consequences. Stop dispatching and skip the rest.
                loader_failed = True
                any_failed = True
                self._db_invalidated = True
                failed_roles.add(spec.integration_role)
                failure = self._envelope(
                    exc,
                    component=f"loader.{spec.integration_role}",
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
                loader_failed = loader_failed or spec.required
                any_failed = True
                failed_roles.add(spec.integration_role)
                failure = self._envelope(
                    exc,
                    component=f"loader.{spec.integration_role}",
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

        while pending and not cancelled and not self._db_invalidated:
            if self._is_cancelled(run_id):
                cancelled = True
                break
            role = next(iter(pending))
            if overlap and "ndvi_year" in pending and ready("ndvi_year"):
                role = "ndvi_year"
            dispatch_loader(role)
            if role in heat_inputs and role in failed_roles:
                stop_water.set()
            if (
                role == "heat_season"
                and role in loader_results
                and download_pool is not None
                and not stop_water.is_set()
                and "urban_heat" in pending
            ):
                water = self._start_water(
                    run_id, pending["urban_heat"][1], download_pool, stop_water
                )

        stop_water.set()
        remaining = [tid for _, tid in pending.values()]
        if cancelled:
            self._cancel_remaining(remaining + plan.indicator_task_ids)
        elif self._db_invalidated:
            self._cancel_remaining(
                remaining,
                error="project database invalidated by a fatal error; remaining loaders not attempted",
                terminal_status="skipped",
            )

        if download_pool is not None:
            # Bounded: every fetch carries its own HTTP timeout. Cancel queued
            # downloads; wait out in-flight ones so process exit never abandons
            # a half-staged cache build. A download that never ran (its
            # upstream failed, or the run stopped first) settles with the
            # loader that needed it.
            download_pool.shutdown(wait=True, cancel_futures=True)
            self._cancel_remaining(
                [
                    download_tid
                    for role, download_tid in plan.download_task_ids.items()
                    if role not in downloads or downloads[role].cancelled()
                ],
                terminal_status="cancelled" if cancelled else "skipped",
                error=None if cancelled else "upstream task failed",
            )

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
        # Split by what the artifact CARRIES, not by cost. The archives are
        # geometry only, independent of the indicator phase, so they overlap it.
        # Anything that carries indicator values (the results snapshot, the value
        # rasters) is not: it reads ``is_current = TRUE`` results, which during the
        # overlap are still the PREVIOUS run's. Value artifacts therefore follow
        # the join below.
        publisher = RunArtifactPublisher(
            project_backend=self._project,
            artifact_root=self._artifact_root,
            config=self._serving,
        )
        # Publication's threads, then the indicator pool: their imports first.
        preload("indicators")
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
        # largest of the three. The per-point results pass below copies its
        # table into a compact arrow table that is held until that pass writes
        # the snapshot file; the tile build that follows holds only that copy.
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
            software=self._software_versions(),
        )

        sample_points = None
        try:
            indicator_result_sets, indicators_failed, cancelled = (
                self._dispatch_indicators(run_id, plan, worker)
            )
            self._lineage_result_sets = dict(indicator_result_sets)
            # The per-point values leave the run here, before the store below
            # lets them go; the snapshot's results pass writes them.
            if not cancelled and self._scenario_id is None:
                sample_points = publisher.sample_point_results(
                    indicator_result_sets, ephemeral_results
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
        # the previous generation to this one: what one run produced, never a mix of
        # two. Indicators that failed are missing from it. A cancelled run leaves the
        # previous pointer untouched, and so does one that produced nothing to show:
        # it ran no indicator (the workflow's data preparation), or those that did
        # not fail are per-point values, which store nothing and are never shown.
        shown: Collection[str] = indicator_result_sets
        if indicators_failed:
            from ghsci.indicators._ephemeral import ephemeral_slugs_to_grain

            shown = indicator_result_sets.keys() - ephemeral_slugs_to_grain().keys()
        published = bool(shown) and not cancelled
        if published:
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

        # Value-carrying artifacts (results snapshots) — the publisher owns the
        # ordering rule (strictly after atomic publication).
        publisher.finish(
            cancelled=cancelled, sample_points=sample_points if published else None
        )
        sample_points = None
        # The map's value rasters: this run's results and, after data preparation,
        # its population and composites. Unlike the archives above, every
        # deployment draws from them, so no serving switch gates them.
        if not cancelled:
            self._publish_rasters()
        if indicators_failed:
            any_failed = True

        # Post-success retention, both best-effort (a failed prune never
        # touches the run status — same discipline as serving artifacts):
        # result history right after its supersessions became real (the
        # publish above), stale Tier-2 artifacts only when this run exercised
        # the full loader chain — an indicator-only run, or one whose optional
        # loader failed, touches no artifacts of that loader, so pruning on it
        # would read them as stale.
        if published:
            self._prune_superseded_results()
        if not cancelled and self._artifact_root is not None:
            from ghsci.orchestration.rasters import prune_grid_layers

            # This run is the project's only writer, and its loaders are done.
            prune_grid_layers(self._project, self._artifact_root)
        if not cancelled and plan.loader_classes and not failed_roles:
            self._prune_stale_project_artifacts(accessed_before=dispatch_started)

        if cancelled:
            return "cancelled"
        if any_failed:
            # ``partial_success`` means "the required loaders completed but some
            # indicators or optional loaders failed". An indicator-only run has
            # no loader phase:
            # if it left nothing to show → ``failed``.
            if not plan.loader_classes and not shown:
                return "failed"
            return "partial_success"
        return "succeeded"

    def _publish_rasters(self) -> None:
        """Write the value rasters the map reads (``rasters.publish_rasters``), then
        drop the superseded ones.

        Best-effort like every serving artifact: a failure leaves the layer "not on
        the map yet" and never touches the run status or canonical data. A failed
        publication prunes nothing: its key set is unknown."""
        if self._artifact_root is None:
            return
        from ghsci.orchestration.rasters import prune_rasters, publish_rasters

        try:
            keep = publish_rasters(self._project, self._artifact_root)
            prune_rasters(self._artifact_root, keep)
        except Exception:  # noqa: BLE001 - serving artifacts are fail-open
            _log.exception("value raster publication failed; run unaffected")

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
                ephemeral_slugs_to_grain=ephemeral_slugs_to_grain(),
                dry_run=False,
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

    def _downloads_source(self, cls: type) -> bool:
        """Whether this run downloads ``cls``'s source, as its own task.

        Only on a normal run: a forced re-download or a source-update check
        fetches inside the loader, which owns those decisions."""
        if self._force_refresh or self._source_update_mode != "use_available":
            return False
        downloads: Callable[..., bool] | None = getattr(cls, "downloads", None)
        role = cls.__loader_spec__.integration_role  # type: ignore[attr-defined]
        return downloads is not None and downloads(
            self._params_by_role.get(role, {}),
            cached=self._cache_enabled and self._cache_dir is not None,
        )

    def _start_water(
        self,
        run_id: RunId,
        tid: TaskId,
        pool: _cf.ThreadPoolExecutor,
        stop: threading.Event,
    ) -> _cf.Future[dict[str, int]] | None:
        params = self._params_by_role.get("urban_heat", {})
        directory = params.get("fetch_cache_dir")
        catalog = self._cache_catalog_path
        if (
            params.get("method") != "legacy_open"
            or self._force_refresh
            or self._source_update_mode != "use_available"
            or not self._cache_enabled
            or not directory
            or catalog is None
        ):
            return None

        def warm() -> dict[str, int]:
            from ghsci._abort import raise_if_aborted
            from ghsci.loaders.builtins import _legacy_heat_files as files

            metrics = TaskPerformanceRecorder()
            with (
                bind_abort_check(lambda: stop.is_set() or self._is_cancelled(run_id)),
                bind_download_progress(self._download_reporter(tid)),
                bind_task_performance(metrics),
            ):
                raise_if_aborted()
                pins = source_catalog_for(str(catalog.resolve())).list_project_sources(
                    str(self._project_id), "urban_heat"
                )
                if any(pin.source_part == "water" for pin in pins):
                    return {}
                files.water_polygons_at(
                    Path(directory) / files.KIND,
                    cache_enabled=True,
                    cache_catalog_path=catalog,
                    force=False,
                )

            return metrics.snapshot().counters

        return pool.submit(warm)

    def _start_downloads(
        self,
        run_id: RunId,
        plan: ApplyDagPlan,
        loader_results: dict[str, Any],
        started: dict[str, _cf.Future[str]],
        pool: _cf.ThreadPoolExecutor,
    ) -> None:
        """Start every planned download whose loader's upstreams have run."""
        planned = {
            cls.__loader_spec__.integration_role: cls  # type: ignore[attr-defined]
            for cls in plan.loader_classes
        }
        for role, download_tid in plan.download_task_ids.items():
            cls = planned[role]
            ups = [
                up
                for up in cls.__loader_spec__.upstream_loaders  # type: ignore[attr-defined]
                if up in planned
            ]
            if role in started or any(up not in loader_results for up in ups):
                continue
            started[role] = pool.submit(
                self._run_download,
                run_id,
                cls,
                download_tid,
                dict(self._params_by_role.get(role, {})),
                {up: loader_results[up] for up in ups},
            )

    def _run_download(
        self,
        run_id: RunId,
        cls: type,
        tid: TaskId,
        params: dict[str, Any],
        upstreams: dict[str, Any],
    ) -> str:
        """One source download, as its own task: the loader's
        ``prefetch_source`` lands the artifact its ``fetch_raw`` will find.
        Returns the task's terminal status."""
        if tid in self._resumed_task_ids:
            return "succeeded"
        role = cls.__loader_spec__.integration_role  # type: ignore[attr-defined]
        self._transition_ready(tid)
        self._mark_running(tid)
        performance = TaskPerformanceRecorder()
        try:
            # Each binding is a contextvar, so a pool thread starts without
            # them: the cancel probe, the transfer counters and the byte count
            # the workflow panel shows.
            with (
                bind_task_performance(performance),
                bind_abort_check(lambda: self._is_cancelled(run_id)),
                bind_download_progress(self._download_reporter(tid)),
            ):
                cls.prefetch_source(  # type: ignore[attr-defined]
                    params,
                    upstreams,
                    cache_dir=self._cache_dir,
                    cache_catalog_path=self._cache_catalog_path,
                    cache_enabled=self._cache_enabled,
                    pinned=self._pinned_for(cls, role, params, upstreams),
                )
        except IndicatorAbortedError:
            self._complete(tid, "cancelled", performance=performance.snapshot())
            return "cancelled"
        except Exception as exc:
            failure = self._envelope(
                exc, component=f"loader.{role}", operation="download"
            )
            self._complete(
                tid,
                "failed",
                error=str(exc),
                failure=failure,
                performance=performance.snapshot(),
            )
            return "failed"
        self._complete(tid, "succeeded", performance=performance.snapshot())
        return "succeeded"

    def _pinned_for(
        self,
        cls: type,
        role: str,
        params: dict[str, Any],
        upstreams: dict[str, Any],
    ) -> dict[str, ResolvedSource]:
        """The project's pins for ``cls``'s sources, decided as the runner
        decides them, so a download never fetches a newer snapshot than the
        loader will accept. Empty for a loader that names no source parts."""
        select = getattr(cls, "source_selector", None)
        if not callable(select) or self._cache_catalog_path is None:
            return {}
        # A loader whose sources can be named without downloading them says how
        # (``source_selector_params``); its runtime params would download the
        # very sources being pinned.
        prepare = getattr(cls, "source_selector_params", None)
        merged = (
            prepare(params, upstreams)
            if callable(prepare)
            else cls.resolve_runtime_params(  # type: ignore[attr-defined]
                params, upstreams, force_refresh=self._force_refresh
            )
        )
        try:
            selectors = select(merged)
        except ValueError:
            # A source that cannot be named yet (OSM with a region that has no
            # bounds) has no pin; the prefetcher skips it, as it always did.
            return {}
        return pinned_sources_for(
            catalog=source_catalog_for(str(self._cache_catalog_path.resolve())),
            project_id=str(self._project_id),
            loader_role=role,
            selectors=selectors,
            mode=self._source_update_mode,
        )

    def _download_reporter(self, task_id: TaskId) -> Callable[[int, int | None], None]:
        """Forward a download's byte count to the row of ``task_id``, the task
        that waits on it, at most once a second and always at the end.

        Display only: a backend with nowhere to keep it gets nothing, and a
        failed write is logged and never stops the download."""
        record = getattr(self._global, "record_download_progress", None)
        last = 0.0

        def report(bytes_done: int, bytes_total: int | None) -> None:
            nonlocal last
            now = time.monotonic()
            if record is None or (now - last < 1.0 and bytes_done != bytes_total):
                return
            last = now
            try:
                record(task_id, bytes_done, bytes_total)
            except Exception:
                _log.debug(
                    "download progress for %s not recorded", task_id, exc_info=True
                )

        return report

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
          stays on this dispatch thread.
        - **Failure cascade**: a failed/skipped slug blocks its dependents
          (required AND optional edges — scheduled-and-failed is an incident,
          not the "absent" case optionality models).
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
            upstream: dict[str, IndicatorResultSetId],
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
                    upstream_result_sets=upstream,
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
            max_workers=max_workers,
            thread_name_prefix="indicator",
            initializer=set_request_principal,
            initargs=(current_principal(),),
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
                    if slug in self._failed_indicators:
                        any_failed = True
                        failed_slugs.add(slug)
                        terminal.add(slug)
                        self._failures.append((slug, self._failed_indicators[slug]))
                        sorter.done(slug)
                        continue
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
                            resumed.indicator_slug != slug
                            or resumed.scenario_id != self._scenario_id
                            or resumed.network_mode != self._network_mode
                        ):
                            raise OrchestrationInvariantError(
                                "completed indicator task references an incompatible "
                                f"result set: {slug} ({resumed.id})"
                            )
                        # Without its values (its grid layer lost or damaged since)
                        # the indicator is computed again below; its task stays the
                        # succeeded one.
                        if (
                            resumed.status == "succeeded"
                            and self._project.grid_layers.holds(resumed)
                        ):
                            worker.adopt_completed_result(
                                resumed,
                                task_id=tid_by_slug[slug],
                                parameters_json=self._params_by_slug.get(slug),
                                methodology=self._methodology,
                                unavailable_upstreams=set(failed_slugs),
                                upstream_result_sets=dict(succeeded),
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
                    unavailable = set(failed_slugs)
                    # Same moment, same finality: the sets this slug's
                    # dependencies produced (or reused, or re-adopted on
                    # resume) in THIS run — the only ones it may read. A copy,
                    # because ``_settle`` keeps adding to ``succeeded``.
                    upstream = dict(succeeded)
                    performance = TaskPerformanceRecorder()
                    performance.sample_memory("start")
                    performance_by_slug[slug] = performance
                    in_flight[
                        pool.submit(
                            _run_measured,
                            slug,
                            tid,
                            unavailable,
                            upstream,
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

    # ---- task and run transition helpers ----------------------------

    def _is_cancelled(self, run_id: RunId) -> bool:
        return self._bus is not None and self._bus.is_cancelled(run_id)

    def _cleanup_terminal_paths(self) -> None:
        """Unlink every path in ``cleanup_paths_on_terminal`` once
        dispatch has settled, just before the run is marked terminal
        (succeeded, failed, cancelled, partial_success) — so anyone
        who sees the terminal status also sees the copies gone.
        Best-effort: failures are logged but don't propagate (a
        leaked copy must never keep the run from turning terminal).
        Codex M6 review #16 caught the staged-source leak that this
        closes."""
        for path in self._cleanup_paths_on_terminal:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                _log.debug("post-terminal cleanup of %s failed", path, exc_info=True)

    def _software_versions(self) -> dict[str, str]:
        if self._software is None:
            self._software = software_versions(
                tippecanoe_path=self._serving.tippecanoe_path
            )
        return self._software

    def _lineage_datasets(self, run_id: RunId) -> tuple[list[Any], list[Any]]:
        """A terminal event's datasets: the files the data this run read was
        loaded from, and the result sets it computed.

        The data is this run's own when it ran loaders, else the data-preparation
        phase it computed on (``ServingArtifactConfig.data_generation``). Either
        way its ingestion runs are the ones that phase made or reused."""
        producer = lineage_producer(self._code_version)
        ran_loaders = self._plan is not None and bool(self._plan.loader_task_ids)
        data_phase = str(run_id) if ran_loaders else self._serving.data_generation
        runs = (
            [
                run
                for run in self._project.ingestion_run.list_by_phase_run(
                    RunId(UUID(data_phase))
                )
                if run.status == "succeeded"
            ]
            if data_phase
            else []
        )
        inputs = input_datasets(self._project, ingestion_runs=runs, producer=producer)
        outputs = output_datasets(
            self._project,
            project_id=self._project_id,
            result_set_ids=[
                self._lineage_result_sets[slug]
                for slug in sorted(self._lineage_result_sets)
            ],
            producer=producer,
        )
        return inputs, outputs

    def _emit_lineage(self, event_type: RunState, run_id: RunId) -> None:
        """Emit a run-level OpenLineage event. Lineage is
        observability — emit failures (slow disk, transient network
        error from a future HTTP transport) must NOT propagate up
        and crash the orchestrator. The run row's terminal status is
        already persisted by the time we reach the terminal emit; a
        START emit failure is recoverable via reconciliation.

        A terminal event names the run's datasets, read from the project
        database; a read that fails, or a database a fatal invalidated, leaves
        them out rather than the event. With no emitter they are not read."""
        inputs: list[Any] = []
        outputs: list[Any] = []
        if (
            event_type is not RunState.START
            and not self._db_invalidated
            and not isinstance(self._lineage, NullLineageEmitter)
        ):
            try:
                inputs, outputs = self._lineage_datasets(run_id)
            except Exception:
                _log.exception(
                    "lineage datasets for run %s could not be read; the event "
                    "names none",
                    run_id,
                )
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
                    job=self._run_kind,
                    software=self._software_versions(),
                    inputs=inputs,
                    outputs=outputs,
                )
            )
        except Exception:
            _log.exception(
                "lineage emit failed (event_type=%s, run_id=%s); "
                "continuing — orchestrator state is unaffected",
                event_type,
                run_id,
            )

    def _transition_ready(self, tid: TaskId) -> None:
        self._global.task.transition_ready([tid])

    def _mark_running(self, tid: TaskId) -> None:
        self._global.task.mark_task_running(tid, started_at=datetime.now(UTC))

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
        when an upstream failure cascades). Each transition is
        stored, so polling sees the cascade.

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
