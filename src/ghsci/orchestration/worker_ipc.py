"""IPC wire protocol between the apply worker subprocess and the API process.

The apply pipeline runs in a separate OS process (see ``worker.py``) so its heavy,
fragile native stack (DuckDB-spatial, GDAL, GEOS, PROJ, PyOsmium, OSMnx, rasterio, Arrow)
cannot corrupt the API process. The worker owns the project DB exclusively; it
cannot touch the global stores (the API owns the control plane and the global DuckDB). So the worker reports run/task progress to the API as a
stream of JSON events, one object per line, over a **dedicated pipe (fd 3)** — NOT
stdout, which the native stack writes to freely and would corrupt the protocol.

Each event mirrors exactly the arguments of the progress write the API must
replay (`RunProgressWriter` / `TaskProgressWriter`), so the API reader can apply
the write to the phase run. This module is the single source of truth for that wire schema; both the
worker (emit) and the API reader (parse) import it.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import datetime
from typing import IO, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from ghsci.performance import TaskPerformanceMetrics
from ghsci.storage.ids import (
    ConfigSnapshotId,
    IndicatorResultSetId,
    IngestionRunId,
    ProjectId,
    ReportRunId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.incident import FailureEnvelope
from ghsci.storage.interfaces.run import RunStatus
from ghsci.storage.interfaces.task import TaskRow, TaskStatus, TaskWrite


class WorkerJob(BaseModel):
    """The fully-serializable apply spec the API hands the worker over stdin.

    The worker cannot read the global DB, so everything it needs to run the
    apply travels here: the run identity, the canonical config + deployment
    (passed explicitly, NOT via env, so a programmatically-built test deployment
    reaches the worker intact), the pre-validated/staged source params from the
    API's Phase-1 staging, and the scratch/artifact/staged paths. The worker
    re-runs ``resolve_apply_args`` (whose project-DB side-effect writes belong in
    the worker) from ``config_json``.
    """

    model_config = ConfigDict(extra="forbid")

    run_id: RunId
    project_id: ProjectId
    config_snapshot_id: ConfigSnapshotId
    principal_id: str | None = None
    """Acting project owner, resolved by the trusted parent, not attribution."""

    # Which workflow phase this execution belongs to, when one owns it.
    #
    # Optional because the two models coexist until the repoint: a run launched
    # by the legacy routes has no phase, and a worker that demanded one could
    # not be started by them. Carried in the job rather than looked up because
    # the worker cannot read the control plane at all — everything it needs
    # travels here, which is the same reason the config and deployment do.
    #
    # The parent replays the worker's events onto the control plane, so this is
    # what will let those events name a phase run instead of a run.
    workflow_run_id: str | None = None
    phase_run_id: str | None = None
    run_kind: Literal["data_preparation", "indicator_computation"] = "data_preparation"
    """Which pipeline this job runs: ``apply`` = the ingest loader chain,
    ``indicator_computation`` = indicator computation against already-ingested
    project state."""
    config_json: str
    deployment_json: str
    canonical_pop_params: dict[str, Any] | None = None
    canonical_osm_params: dict[str, Any] | None = None
    canonical_region_params: dict[str, Any] | None = None
    canonical_gtfs_params: list[dict[str, Any]] | None = None
    canonical_custom_areas_params: dict[str, Any] | None = None
    gtfs_link_queries: dict[str, str] = {}
    """The kept keys of the project's pasted links, by ``feed_id``
    (``GtfsLinkKeys.for_run``): a credential, so it travels like the revealed
    secrets of ``deployment_json``, over stdin only, and never in ``config_json``
    or the canonical params, whose links have none."""
    indicator_slugs: list[str] | None = None
    indicator_params_by_slug: dict[str, dict[str, Any]] | None = None
    disabled_indicator_slugs: list[str] | None = None
    network_mode: str | None = None
    uploads_dir: str | None = None
    uploads_max_size_bytes: int | None = None
    staging_dir: str | None = None
    scratch_dir: str
    artifact_dir: str | None = None
    cache_dir: str | None = None
    """Cross-project Tier-1 cache root (``deployment.cache.dir``)."""
    cache_catalog_path: str | None = None
    """SQLite cache metadata/lease catalog; payload bytes stay on disk."""
    staged_paths: list[str] = []
    completed_task_keys: list[str] = []
    """Tasks already succeeded before a restart."""
    completed_tasks: list[TaskRow] = []
    """Durable completed rows, including outputs the resumed executor adopts."""
    failed_indicators: dict[str, str] = {}
    """Indicators that failed before a restart, with the reason; not tried again."""
    pmtiles_data_generation: str | None = None
    """Serving-tiles directory key for an ``indicator_computation`` job — the
    current data-preparation phase run id the map client fetches
    (``tiles/<id>/``). ``None`` disables the indicator-phase tile build."""
    code_version: str
    created_by: str = "api"
    trace_context: str | None = None
    source_update_mode: Literal[
        "use_available", "check_for_updates", "force_redownload"
    ] = "use_available"
    data_dir: str | None = None
    """Storage root, so the worker can express paths relative to it rather than
    leaking the deployment's absolute layout into records the API serves."""
    diagnostics_log_uri: str | None = None
    """Where THIS run's worker log actually landed, chosen by the parent.

    The parent selects it because only that side knows whether the durable
    artifacts location was writable or whether it fell back to scratch — and an
    incident must name the file that exists, not the one that was intended. The
    worker stamps this onto every envelope it builds."""


class _Event(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TasksPlanned(_Event):
    """Worker built + persisted the DAG. API → ``task.bulk_insert_tasks``."""

    type: Literal["tasks_planned"] = "tasks_planned"
    tasks: list[TaskWrite]


class RunRunning(_Event):
    """API → ``run.mark_run_running`` + publish run_status(running)."""

    type: Literal["run_running"] = "run_running"
    run_id: RunId
    started_at: datetime


class TaskReady(_Event):
    """API → ``task.transition_ready([task_id])`` + publish task_status(ready)."""

    type: Literal["task_ready"] = "task_ready"
    task_id: TaskId


class TaskRunning(_Event):
    """API → ``task.mark_task_running`` + publish task_status(running)."""

    type: Literal["task_running"] = "task_running"
    task_id: TaskId
    started_at: datetime


class TaskComplete(_Event):
    """API → ``task.complete_task`` + publish task_status(terminal)."""

    type: Literal["task_complete"] = "task_complete"
    task_id: TaskId
    status: TaskStatus
    completed_at: datetime
    ingestion_run_id: IngestionRunId | None = None
    indicator_result_set_id: IndicatorResultSetId | None = None
    report_run_id: ReportRunId | None = None
    error: str | None = None
    failure: FailureEnvelope | None = None
    performance_json: TaskPerformanceMetrics | None = None
    """Carried ON the terminal event rather than sent as a separate
    ``IncidentRaised``: two events can half-arrive if the pipe closes between
    them, leaving a failed task nobody can explain or an incident whose run
    still looks in flight. One event, one transaction on the parent side."""


class RunComplete(_Event):
    """Terminal. API → ``run.complete_run`` + publish run_status + clear cancel."""

    type: Literal["run_complete"] = "run_complete"
    run_id: RunId
    status: RunStatus
    completed_at: datetime
    error: str | None = None
    failure: FailureEnvelope | None = None
    """Run-scoped failures: preparation, project-open, and the worker crash
    guard — which fails the whole run without any single task owning the
    crash."""


class TaskDownloadProgress(_Event):
    """How much of the download ``task_id`` waits on has arrived. Sent at most
    about once a second while it lasts; display only, so the API keeps just the
    latest one."""

    type: Literal["task_download_progress"] = "task_download_progress"
    task_id: TaskId
    bytes_done: int
    bytes_total: int | None = None


class LogEvent(_Event):
    """Forwarded to the API logger / per-run log. Also used to report the worker
    pid (so tests can assert the apply ran in a different process)."""

    type: Literal["log"] = "log"
    level: str = "info"
    message: str
    pid: int | None = None


class Heartbeat(_Event):
    """Liveness tick so the API reader can distinguish a slow worker from a dead
    one without waiting for the next real transition."""

    type: Literal["heartbeat"] = "heartbeat"
    ts: datetime


WorkerEvent = Annotated[
    TasksPlanned
    | RunRunning
    | TaskReady
    | TaskRunning
    | TaskComplete
    | RunComplete
    | TaskDownloadProgress
    | LogEvent
    | Heartbeat,
    Field(discriminator="type"),
]

_ADAPTER: TypeAdapter[WorkerEvent] = TypeAdapter(WorkerEvent)


def parse_line(line: str) -> WorkerEvent:
    """Validate one JSON line into a ``WorkerEvent`` (raises on malformed input)."""
    return _ADAPTER.validate_json(line)


_EMIT_LOCK = threading.Lock()


def emit(stream: IO[str], event: WorkerEvent) -> None:
    """Write one event as a JSON line and flush (line-buffered protocol).

    One line, under one lock: the heartbeat thread and the source-download
    threads emit beside the dispatch thread, and two lines written at once
    would interleave into one the reader cannot parse."""
    line = event.model_dump_json() + "\n"
    with _EMIT_LOCK:
        stream.write(line)
        stream.flush()


def read_events(stream: IO[str]) -> Iterator[WorkerEvent]:
    """Yield parsed events from a line-delimited stream until EOF.

    Blank lines are skipped. A line that fails to parse raises — callers that
    must tolerate interleaved non-protocol noise should use a dedicated fd for
    the protocol (the worker writes events to fd 3, never stdout).
    """
    for raw in stream:
        line = raw.strip()
        if not line:
            continue
        yield parse_line(line)


__all__ = [
    "Heartbeat",
    "LogEvent",
    "RunComplete",
    "RunRunning",
    "TaskComplete",
    "TaskDownloadProgress",
    "TaskReady",
    "TaskRunning",
    "TasksPlanned",
    "WorkerEvent",
    "WorkerJob",
    "emit",
    "parse_line",
    "read_events",
]
