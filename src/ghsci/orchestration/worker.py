"""Apply worker subprocess entrypoint: ``python -m ghsci.orchestration.worker``.

Reads a :class:`~ghsci.orchestration.worker_ipc.WorkerJob` (JSON) from **stdin**,
runs the apply pipeline against the project DB it owns exclusively, and reports
run/task progress as ``worker_ipc`` events on **fd 3** (a dedicated pipe — NOT
stdout, which the native GDAL/pyrosm/rasterio stack writes to freely).

Process isolation is the whole point: the apply's heavy native stack runs here,
so a crash (even a SIGSEGV) only fails this run — the API process is untouched.
Exit code 0 means a clean run (success OR a reported failed/cancelled run, whose
terminal status went out via fd 3 ``run_complete``). A nonzero exit / crash
*without* a terminal ``run_complete`` tells the API the worker died and the run
must be marked failed.

SIGTERM → cooperative cancel: the handler flips the ``WorkerEventBus`` flag the
orchestrator polls between tasks (``POST /runs/{id}/cancel`` sends it).
"""

from __future__ import annotations

import os
import signal
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any


def _build_lineage(deployment: Any) -> Any:
    """File lineage emitter from the deployment, falling back to a no-op.

    Lineage is best-effort observability — a misconfig must not stop the apply.
    """
    from ghsci.orchestration.lineage import FileLineageEmitter, NullLineageEmitter

    try:
        if deployment.lineage.transport == "file" and deployment.lineage.file_path:
            return FileLineageEmitter(deployment.lineage.file_path)
    except Exception:  # noqa: BLE001 - never block the apply on lineage setup
        pass
    return NullLineageEmitter()


def main() -> int:
    from ghsci.orchestration.worker_ipc import LogEvent, WorkerJob, emit

    job = WorkerJob.model_validate_json(sys.stdin.read())

    # The protocol channel is a dedicated inherited pipe whose fd number the
    # parent passes via env (default 3) — kept off stdout/stderr so the native
    # stack's noise can't corrupt the JSON stream. Line-buffered.
    ipc_fd = int(os.environ.get("GHSCI_WORKER_IPC_FD", "3"))
    fd3 = os.fdopen(ipc_fd, "w", buffering=1)

    def _emit(event: Any) -> None:
        emit(fd3, event)

    _emit(
        LogEvent(message=f"apply worker started for run {job.run_id}", pid=os.getpid())
    )

    from ghsci.orchestration.worker_adapters import (
        WorkerEventBus,
        WorkerGlobalBackend,
        stream_emitter,
    )

    bus = WorkerEventBus()

    def _on_term(signum: int, frame: FrameType | None) -> None:
        bus.request_cancel(job.run_id)

    signal.signal(signal.SIGTERM, _on_term)

    from ghsci.settings import DeploymentConfig, ProjectConfig

    deployment = DeploymentConfig.model_validate_json(job.deployment_json)
    config = ProjectConfig.model_validate_json(job.config_json)

    from ghsci.storage.duckdb.worker_storage import open_project_backend_standalone

    project_backend = open_project_backend_standalone(deployment, job.project_id)

    from ghsci.indicators import indicator_registry

    project_backend.indicator_catalog.sync(indicator_registry.to_manifest())

    from ghsci.orchestration.resolver import resolve_apply_args

    args = resolve_apply_args(
        config,
        project_backend,
        uploads_dir=job.uploads_dir,
        uploads_max_size_bytes=job.uploads_max_size_bytes,
        staging_dir=job.staging_dir,
        canonical_pop_params=job.canonical_pop_params,
        canonical_osm_params=job.canonical_osm_params,
        canonical_region_params=job.canonical_region_params,
    )

    from ghsci.storage.interfaces.run import RunRow

    # The orchestrator's prepare()/dispatch() only read ``.id`` off this row; the
    # API already persisted the canonical run row via open_apply_atomic.
    run_row = RunRow(
        id=job.run_id,
        project_id=job.project_id,
        config_snapshot_id=job.config_snapshot_id,
        kind="apply",
        status="pending",
        created_by=job.created_by,
        code_version=job.code_version,
        trace_context=job.trace_context,
        created_at=datetime.now(UTC),
    )
    global_backend = WorkerGlobalBackend(run_row=run_row, emit=stream_emitter(fd3))

    from ghsci.orchestration import Orchestrator

    orch = Orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=job.project_id,
        config_snapshot_id=job.config_snapshot_id,
        scratch_dir=Path(job.scratch_dir),
        artifact_dir=Path(job.artifact_dir) if job.artifact_dir else None,
        code_version=job.code_version,
        loader_classes=args.loader_classes,
        indicator_slugs=args.indicator_slugs,
        sources=args.sources,
        params_by_role=args.params_by_role,
        network_mode=args.network_mode,
        created_by=job.created_by,
        trace_context=job.trace_context,
        # WorkerEventBus is a duck-typed stand-in (publish no-op; is_cancelled
        # reads the SIGTERM flag) — see worker_adapters.
        event_bus=bus,  # type: ignore[arg-type]
        lineage_emitter=_build_lineage(deployment),
        cleanup_paths_on_terminal=[Path(p) for p in job.staged_paths],
    )
    # prepare() emits tasks_planned + run_running; dispatch() emits per-task +
    # run_complete. Both go to fd 3 via the WorkerGlobalBackend. The orchestrator
    # never raises out of dispatch() (it marks the run failed best-effort and
    # returns), so a clean exit 0 here means a terminal status WAS reported.
    orch.prepare(run_row=run_row)
    orch.dispatch()
    fd3.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
