"""Apply worker subprocess entrypoint: ``python -m ghsci.orchestration.worker``.

Reads a :class:`~ghsci.orchestration.worker_ipc.WorkerJob` (JSON) from **stdin**,
runs the apply pipeline against the project DB it owns exclusively, and reports
run/task progress as ``worker_ipc`` events on **fd 3** (a dedicated pipe — NOT
stdout, which the native GDAL/PyOsmium/OSMnx/rasterio stack writes to freely).

Process isolation is the whole point: the apply's heavy native stack runs here,
so a crash (even a SIGSEGV) only fails this run — the API process is untouched.
Exit code 0 means a clean run (success OR a reported failed/cancelled run, whose
terminal status went out via fd 3 ``run_complete``). A nonzero exit / crash
*without* a terminal ``run_complete`` tells the API the worker died and the run
must be marked failed.

SIGTERM → cancel: the handler flips the ``WorkerEventBus`` flag the orchestrator
polls between tasks (``POST /runs/{id}/cancel`` sends it) and interrupts the
statement running now, which would otherwise hold the cancel until it ends.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any

from ghsci.orchestration.lineage import build_lineage_emitter
from ghsci.orchestration.worker_ipc import WorkerJob
from ghsci.principal import acting_as
from ghsci.storage.interfaces.backend import ProjectBackend

# Exit code when the worker self-terminates after being orphaned (the API parent
# died). Distinct from 0 (clean run) and 1 (crash) so the worker log is unambiguous.
_EXIT_ORPHANED = 3

# Well under any reconciliation window, so a missed tick is not a dead worker.
# The cost is one tiny JSON line per interval on a pipe the parent is already
# draining continuously.
_HEARTBEAT_INTERVAL_S = 10.0

# The spawner (worker_runner.spawn_worker) passes the READ end of a liveness pipe
# whose WRITE end the API holds open for this worker's lifetime; its fd number
# arrives via this env var.
_LIVENESS_FD_ENV = "GHSCI_PARENT_LIVENESS_FD"


def _watch_liveness_and_exit(liveness_fd: int) -> None:
    """Self-terminate the instant this worker is orphaned by the API.

    The apply worker holds the per-project DuckDB **write lock** — a POSIX ``fcntl``
    lock the kernel releases the moment the holding process dies — for the whole
    run. It is a subprocess of the API, and POSIX does NOT kill a child when its
    parent dies, so if the API exits in a way that skips the lifespan cleanup
    (``kill -9``, a ``uvicorn --reload`` hard restart of the server child, a crash),
    this process would be reparented to init and keep the lock, blocking the next
    start (``IO Error: Could not set lock ... Conflicting lock is held ... by PID``).

    The guard is a **pipe-EOF watchdog** — the canonical, race-free way to couple a
    child's death to its parent's (recommended by the CPython maintainers for this
    exact problem, cpython#111873). The API holds the WRITE end of this pipe; we
    block reading the READ end. The parent dying for ANY reason closes its write end
    → ``os.read`` returns EOF instantly (no polling, no PID-reuse race) → we exit
    hard. ``os._exit`` (not ``sys.exit``) skips atexit/finally that could block on
    the now-broken IPC pipe; the OS releases the DuckDB lock on exit and the API's
    startup reconcile marks the orphaned run failed.
    """
    try:
        # The parent never writes — it holds the fd open purely as a liveness token.
        # A returned byte (reserved for a future explicit "stop") is a no-op; EOF
        # (b"") means the write end — and thus the parent — is gone.
        while os.read(liveness_fd, 1):
            pass
    except OSError:
        pass  # pipe broken ⇒ parent gone, treated like EOF
    os._exit(_EXIT_ORPHANED)


def _install_parent_death_watch() -> None:
    """Start the orphan self-terminate watchdog as a daemon thread, reading the
    liveness pipe the spawner passed via ``GHSCI_PARENT_LIVENESS_FD``. A no-op when
    that env var is absent (direct invocation / tests not spawned through the API)."""
    fd_str = os.environ.get(_LIVENESS_FD_ENV)
    if fd_str is None:
        return
    threading.Thread(
        target=_watch_liveness_and_exit,
        args=(int(fd_str),),
        name="parent-death-watch",
        daemon=True,
    ).start()


def _resolve_worker_apply_args(
    deployment: Any, config: Any, project_backend: ProjectBackend, job: Any
) -> Any:
    """Resolve the loader chain + params for the worker, mirroring the in-process
    apply path (``projects.py``).

    Population Mode-B fetch (WorldPop/GHSL presets) needs ``fetch_cache_dir``,
    which the resolver injects only when ``population_cache_dir`` is passed. The
    worker derives it from its own ``deployment`` (a plain ``cache.dir`` subdir —
    no job-schema change), keeping it single-sourced with ``CacheSettings.dir_for``.
    Extracted so the wiring is unit-testable without the full stdin/subprocess
    harness (cf. ``build_lineage_emitter``).
    """
    from ghsci.orchestration.resolver import (
        StaticApplyConfigResult,
        resolve_apply_args,
    )

    # Re-run resolution from the IPC job's pre-staged canonical params (the API
    # staged the source files in its Phase-1). Reassemble the WHOLE
    # StaticApplyConfigResult so resolution never re-stages anything (an apply
    # job always carries the mandatory pop + osm canonical params).
    assert job.canonical_pop_params is not None
    assert job.canonical_osm_params is not None
    static_config = StaticApplyConfigResult(
        canonical_pop_params=job.canonical_pop_params,
        canonical_osm_params=job.canonical_osm_params,
        canonical_region_params=job.canonical_region_params,
        canonical_gtfs_params=job.canonical_gtfs_params or [],
        canonical_custom_areas_params=job.canonical_custom_areas_params,
    )
    from ghsci.orchestration.network_rollout import select_network_backend

    rollout = deployment.executor
    street_network = getattr(config, "street_network", None)
    backend = (
        select_network_backend(
            configured=street_network.builder_backend,
            mode=rollout.network_backend_rollout_mode,
        )
        if street_network is not None
        else None
    )
    return resolve_apply_args(
        config,
        project_backend,
        static_config=static_config,
        population_cache_dir=deployment.cache.dir_for("population"),
        gtfs_cache_dir=deployment.cache.dir_for("gtfs"),
        climate_cache_dir=deployment.cache.dir_for("climate"),
        cache_catalog_path=(
            Path(job.cache_catalog_path) if job.cache_catalog_path else None
        ),
        cache_enabled=deployment.cache.enabled,
        transitland_api_key=deployment.gtfs.transitland_key(),
        gtfs_link_queries=job.gtfs_link_queries,
        gtfs_link_deadline_s=deployment.gtfs.link_download_deadline_s,
        network_builder_backend=backend,
        legacy_fold_engine=rollout.legacy_fold_engine,
    )


def _resolve_run_phases(
    deployment: Any, config: Any, project_backend: ProjectBackend, job: Any
) -> dict[str, Any]:
    """Orchestrator phase arguments for this job's ``run_kind``.

    ``apply`` = the ingest loader chain, no indicators (resolved via
    ``resolve_apply_args``); ``indicator_computation`` = the schedulable indicator
    set against prior ingested state, no loaders (resolved via
    ``resolve_indicator_run_args``). Extracted so the branch is
    unit-testable without the stdin/subprocess harness (cf.
    ``_resolve_worker_apply_args``)."""
    # The project's science version rides every branch the same way
    # network_mode does; the worker stamps it into result-set parameters.
    methodology = getattr(config, "methodology", "legacy_v0")
    if job.run_kind == "indicator_computation":
        if job.indicator_slugs is not None:
            return {
                "loader_classes": [],
                "indicator_slugs": job.indicator_slugs,
                "sources": {},
                "params_by_role": {},
                "params_by_slug": job.indicator_params_by_slug or {},
                "disabled_slugs": set(job.disabled_indicator_slugs or []),
                "network_mode": job.network_mode or "ghsci_pedestrian",
                "methodology": methodology,
            }
        from ghsci.orchestration.resolver import resolve_indicator_run_args

        ind_args = resolve_indicator_run_args(config, project_backend)
        return {
            "loader_classes": [],
            "indicator_slugs": ind_args.indicator_slugs,
            "sources": {},
            "params_by_role": {},
            "params_by_slug": ind_args.params_by_slug,
            "disabled_slugs": set(ind_args.disabled_slugs),
            "network_mode": ind_args.network_mode,
            "methodology": methodology,
        }
    args = _resolve_worker_apply_args(deployment, config, project_backend, job)
    return {
        "loader_classes": args.loader_classes,
        "indicator_slugs": [],
        "sources": args.sources,
        "params_by_role": args.params_by_role,
        "params_by_slug": {},
        "disabled_slugs": set(),
        "network_mode": args.network_mode,
        "methodology": methodology,
    }


def _open_project_backend_for(deployment: Any, project_id: Any) -> ProjectBackend:
    """The worker's project-tier handle, honouring ``storage.backend``.

    DuckDB keeps its standalone open — exclusive file writer, no global
    handle, lease riding on the backend. Every other backend resolves through
    the same registry the composition root uses, which means loading the
    edition overlay first: this subprocess never built an app, so nothing has
    registered the adapter yet. Until this branch existed the worker hardcoded
    the DuckDB open, and a Postgres deployment computed every run into a
    project file the API no longer reads.
    """
    if deployment.storage.backend == "duckdb":
        from ghsci.storage.duckdb.worker_storage import (
            open_project_backend_standalone,
        )

        return open_project_backend_standalone(deployment, project_id)

    from ghsci.editions import load_edition_overlay
    from ghsci.storage.manager import StorageManager

    load_edition_overlay(deployment.edition)
    backend = StorageManager(deployment=deployment).open_project_backend(project_id)
    # Same startup duty the DuckDB standalone performs inside its helper: a
    # crashed predecessor's in-flight rows must not read as current.
    if deployment.executor.reconcile_orphaned_at_startup:
        backend.ingestion_run.reconcile_orphaned()
        backend.indicator_result.reconcile_orphaned()
    return backend


def main() -> int:
    # Die with the API. A subprocess child outlives a parent killed without running
    # our lifespan cleanup (kill -9, a --reload restart, a crash), keeping the
    # project-DB write lock. Watch the parent-liveness pipe and exit on EOF the
    # moment we're orphaned. Installed first, before reading stdin, so even a hang
    # here can't strand the lock.
    _install_parent_death_watch()

    # Identify this process's ROLE before any backend opens a pool: the
    # Postgres adapter stamps it into application_name, which is how
    # pg_stat_activity tells an apply worker's load apart from the API's.
    os.environ.setdefault("GHSCI_PROCESS_ROLE", "worker")

    job = WorkerJob.model_validate_json(sys.stdin.read())
    with acting_as(job.principal_id):
        return _run_job(job)


def _run_job(job: WorkerJob) -> int:
    """Execute one job under its explicit, restored-on-exit acting principal."""
    import traceback

    from ghsci.orchestration.worker_ipc import (
        Heartbeat,
        LogEvent,
        RunComplete,
        emit,
    )

    # The protocol channel is a dedicated inherited pipe whose fd number the
    # parent passes via env (default 3) — kept off stdout/stderr so the native
    # stack's noise can't corrupt the JSON stream. Line-buffered.
    ipc_fd = int(os.environ.get("GHSCI_WORKER_IPC_FD", "3"))
    fd3 = os.fdopen(ipc_fd, "w", buffering=1)

    def _emit(event: Any) -> None:
        emit(fd3, event)

    _emit(
        LogEvent(
            message=f"{job.run_kind} worker started for run {job.run_id}",
            pid=os.getpid(),
        )
    )

    # Liveness ticks. The Heartbeat event has existed in the protocol since the
    # worker was written and never had an emitter, which left the parent unable
    # to tell a slow phase from a dead one: a loader can legitimately run for
    # fifteen minutes without producing a single task transition. Without this,
    # periodic reconciliation cannot touch a running attempt at all, because a
    # live one and an abandoned one look identical.
    #
    # A daemon thread, so it can never hold the process open, and it writes to
    # the same line-buffered fd the real events use — the emit path is already
    # the only writer contract that matters here.
    stop_heartbeat = threading.Event()

    def _heartbeat() -> None:
        while not stop_heartbeat.wait(_HEARTBEAT_INTERVAL_S):
            try:
                _emit(Heartbeat(ts=datetime.now(UTC)))
            except Exception:  # noqa: BLE001 - liveness must never kill the run
                return

    threading.Thread(
        target=_heartbeat, name=f"worker-heartbeat-{job.run_id}", daemon=True
    ).start()

    from ghsci.orchestration.worker_adapters import (
        WorkerEventBus,
        WorkerGlobalBackend,
        stream_emitter,
    )

    bus = WorkerEventBus()
    opened: list[ProjectBackend] = []

    def _on_term(signum: int, frame: FrameType | None) -> None:
        bus.request_cancel(job.run_id)
        # The flag is polled between tasks, so a cancel also interrupts the
        # statement running now; otherwise it waits for that statement however
        # long it takes. Off the signal path: a cancel request is a round trip.
        for backend in opened:
            threading.Thread(
                target=backend.interrupt_running_statements,
                name=f"worker-cancel-{job.run_id}",
                daemon=True,
            ).start()

    signal.signal(signal.SIGTERM, _on_term)

    # Everything from config-load through dispatch runs under a final crash guard:
    # if a catchable error escapes (e.g. a DuckDB FATAL surfacing as a Python
    # _duckdb.FatalException rather than SIGABRT), emit a terminal run_complete
    # (failed) so the run reaches a terminal state instead of the parent reporting
    # "exited without a terminal run state". A true SIGABRT can't be caught here —
    # PYTHONFAULTHANDLER (set by the parent) dumps the native stack to this log,
    # and the parent's reaper still marks the run failed on the abnormal exit.
    try:
        from ghsci.settings import DeploymentConfig
        from ghsci.settings.draft import project_config_from_stored_json

        deployment = DeploymentConfig.model_validate_json(job.deployment_json)
        config = project_config_from_stored_json(job.config_json)

        # Structured logging + correlation context for the subprocess: every
        # worker log line carries the originating trace_id (from the launching
        # request) plus run/project/worker_pid, so a subprocess log can be tied
        # back to the request that spawned it.
        from ghsci.observability import (
            bind_log_context,
            configure_logging,
            trace_id_from_traceparent,
        )

        configure_logging(deployment)
        bind_log_context(
            worker_pid=os.getpid(),
            run_id=job.run_id,
            project_id=job.project_id,
            trace_id=trace_id_from_traceparent(job.trace_context),
        )

        project_backend = _open_project_backend_for(deployment, job.project_id)
        opened.append(project_backend)

        from ghsci.indicators import indicator_registry

        project_backend.indicator_catalog.sync(indicator_registry.to_manifest())

        # Apply jobs run the ingest loader chain (no indicators); indicator_computation
        # jobs run the schedulable-indicator set against prior ingested state
        # (no loaders). Same Orchestrator either way — one phase is just empty.
        phases = _resolve_run_phases(deployment, config, project_backend, job)

        from ghsci.storage.interfaces.run import RunRow

        # The orchestrator's prepare()/dispatch() only read ``.id`` off this row;
        # the API already persisted the canonical run row.
        run_row = RunRow(
            id=job.run_id,
            project_id=job.project_id,
            config_snapshot_id=job.config_snapshot_id,
            kind=job.run_kind,
            status="pending",
            created_by=job.created_by,
            code_version=job.code_version,
            trace_context=job.trace_context,
            created_at=datetime.now(UTC),
        )
        global_backend = WorkerGlobalBackend(
            run_row=run_row,
            emit=stream_emitter(fd3),
            completed_tasks=job.completed_tasks,
        )

        from ghsci.orchestration import Orchestrator
        from ghsci.orchestration.publication import ServingArtifactConfig

        orch = Orchestrator(
            global_backend=global_backend,
            project_backend=project_backend,
            project_id=job.project_id,
            config_snapshot_id=job.config_snapshot_id,
            scratch_dir=Path(job.scratch_dir),
            artifact_dir=Path(job.artifact_dir) if job.artifact_dir else None,
            cache_dir=Path(job.cache_dir) if job.cache_dir else None,
            cache_catalog_path=(
                Path(job.cache_catalog_path) if job.cache_catalog_path else None
            ),
            # Honour the global caching kill switch for the osmnx HTTP cache (the
            # production apply path builds the network here).
            cache_enabled=deployment.cache.enabled,
            code_version=job.code_version,
            loader_classes=phases["loader_classes"],
            indicator_slugs=phases["indicator_slugs"],
            sources=phases["sources"],
            params_by_role=phases["params_by_role"],
            params_by_slug=phases["params_by_slug"],
            disabled_slugs=phases["disabled_slugs"],
            indicator_max_workers=deployment.executor.indicator_workers,
            network_mode=phases["network_mode"],
            methodology=phases["methodology"],
            force_refresh=(
                job.run_kind == "data_preparation"
                and job.source_update_mode == "force_redownload"
            ),
            source_update_mode=job.source_update_mode,
            # Tiles and snapshots both build during the INDICATOR run
            # (publish gate below): they derive from committed results, and the
            # data-preparation phase completes at its last loader instead of
            # blocking ~20 s on tippecanoe (Turin measure). Read from the
            # deployment here rather than carried on WorkerJob — the subprocess
            # already has the config, so the IPC surface stays as it was.
            serving=ServingArtifactConfig.from_spatial_serving(
                deployment.spatial_serving,
                data_generation=job.pmtiles_data_generation,
                publish=job.run_kind == "indicator_computation",
            ),
            created_by=job.created_by,
            trace_context=job.trace_context,
            # WorkerEventBus is a stand-in (is_cancelled reads the SIGTERM flag)
            # — see worker_adapters.
            event_bus=bus,
            lineage_emitter=build_lineage_emitter(deployment, strict=False),
            cleanup_paths_on_terminal=[Path(p) for p in job.staged_paths],
            completed_task_keys=set(job.completed_task_keys),
        )
        # prepare() emits tasks_planned + run_running; dispatch() emits per-task +
        # run_complete. The orchestrator never raises out of dispatch() (it marks
        # the run failed best-effort and returns), so a clean exit 0 means a
        # terminal status WAS reported.
        orch.prepare(run_row=run_row)
        from ghsci.orchestration.preload import warn_on_thread_imports

        warn_on_thread_imports()
        orch.dispatch()
    except Exception as exc:  # noqa: BLE001 - final worker crash guard
        error = f"worker crashed: {type(exc).__name__}: {exc}"
        traceback.print_exc()
        # The run-scoped incident. Nothing here has a task to file it under (a
        # configuration the resolver refuses, a project that will not open), and
        # without it the failure screen can only say the run did not complete.
        try:
            from ghsci.diagnostics import FailureEnvelopeFactory
            from ghsci.redaction import Redactor

            failure = FailureEnvelopeFactory(
                redactor=Redactor(job.data_dir or job.scratch_dir),
                runtime_manifest=dict,
            ).from_exception(exc, component="worker", operation="prepare")
        except Exception:  # noqa: BLE001 - the run must still reach a terminal state
            failure = None
        try:
            _emit(LogEvent(level="error", message=error, pid=os.getpid()))
            _emit(
                RunComplete(
                    run_id=job.run_id,
                    status="failed",
                    completed_at=datetime.now(UTC),
                    error=error,
                    failure=failure,
                )
            )
        except Exception:  # noqa: BLE001 - parent still has the EOF fallback
            pass
        fd3.flush()
        return 1
    fd3.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
