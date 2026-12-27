"""Shared helpers for routes that touch a per-project DuckDB.

The app keeps each per-project DuckDB to a SINGLE writer at any instant, composing
DuckDB's two documented concurrency patterns:

- **Steady state (idle + in-process computes):** the API process is the sole
  in-process owner; DuckDB MVCC serves the API's reads concurrently with the
  in-process compute's writes. So a project-DB READ is always fine here.
- **Isolated phases (a worker subprocess):** a cross-process mutex handoff — the
  API releases its handle (``close_project_backend``) before spawning a
  crash-isolated subprocess that opens the file read-write; DuckDB then blocks any
  cross-process open, so the API genuinely cannot read until the subprocess exits.
  On Postgres only data preparation keeps readers out (see
  :func:`project_db_locked`).

Therefore project-DB **readers guard on** :func:`project_db_locked` (a *subprocess*
holds the file), NOT on :func:`executing_phase` (any-kind) — an in-process compute
must not block reads. Centralised here so no reader forgets the rule.

**This module is no longer the enforcement.** Readers did forget the rule — three
paths opened the database with no guard at all, and one of them was the analysis
poll the SPA runs continuously during exactly the phase that uses a subprocess.
The hard boundary now lives underneath every caller, in
``storage.duckdb.connection.open_project_connection``, which takes a cross-process
lease before it will hand out a connection at all (see the "Per-project ownership"
section of ``docs/architecture/02_DATABASE_ARCHITECTURE.md``).

What remains here is the *polite* layer, and still worth using: it lets a route
answer ``pipeline_running`` — a specific, honest 409 the UI already understands —
instead of letting the storage layer refuse with a generic one. Skipping it is now
a worse error message rather than a corrupted ingest.

Activity is read from the workflow control plane: the active workflow's
currently executing phase; :func:`assert_not_busy` is the one question
destructive routes ask.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import Request

from ghsci.api.errors import PipelineRunningError
from ghsci.api.map_generation import (
    resolve_current_map_generation,
    unsettled_preparation,
)
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.workflow import IN_FLIGHT_PHASE_STATUSES


def _in_flight_phase(plane: Any, workflow_id: str) -> Any:
    """The workflow's first in-flight ``PhaseRunRow``, or ``None``."""
    return next(
        (
            phase
            for phase in plane.workflow.list_phases(workflow_id)
            if phase.status in IN_FLIGHT_PHASE_STATUSES
        ),
        None,
    )


def executing_phase(request: Request, project_id: UUID) -> Any:
    """The active workflow's currently executing ``PhaseRunRow``, or ``None``.

    Use this when the *phase kind* matters (the layers manifest reports data
    preparation as "building" but an indicator compute as "computing"). For
    deciding whether a READ must wait, use :func:`project_db_locked` — an
    in-process compute is in flight but does NOT lock the file against reads.
    """
    plane = request.app.state.control_plane
    active = plane.workflow.find_active_workflow(str(project_id), "")
    if active is None:
        return None
    return _in_flight_phase(plane, active.id)


def project_db_locked(request: Request, project_id: UUID) -> bool:
    """True iff a **subprocess** currently owns the project database against the
    API's reads.

    On DuckDB that is any tracked worker: it holds the per-project file
    read-write, and DuckDB blocks a cross-process open (verified). On Postgres
    the database serves reads beside a writing worker, so only data preparation
    still locks readers out: it rewrites the canonical rows they would otherwise
    see half-replaced. An indicator worker writes only result sets that stay
    private until it publishes, so its run must not blank the layers that data
    preparation has just published.

    A spawned worker is tracked by phase-run id by the ``WorkerSupervisor``
    (``app.state.worker_supervisor``). In-process phases share the API's own
    connection, so reads are served → ``False``. **Project-DB readers guard on
    this**.
    """
    return blocking_phase_key(request, project_id) is not None


def blocking_phase_key(request: Request, project_id: UUID) -> str | None:
    """Identify the worker blocking reads in the same check as the lock."""
    phase = executing_phase(request, project_id)
    if phase is None or not request.app.state.worker_supervisor.is_tracked(
        UUID(phase.id)
    ):
        return None
    deployment = getattr(request.app.state, "deployment", None)
    on_postgres = deployment is not None and deployment.storage.backend != "duckdb"
    if on_postgres and phase.phase_key == "indicator_computation":
        return None
    return str(phase.phase_key)


def ensure_project_readable(request: Request, project_id: UUID) -> None:
    """``PipelineRunningError`` (409 ``pipeline_running``) while a subprocess
    owns the project database against reads (:func:`project_db_locked`)."""
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))


def open_project_backend_or_404(request: Request, project_id: UUID) -> Any:
    """Open the per-project backend; 404 (``UnknownProjectError``) if the project
    is absent. Readers MUST first check :func:`project_db_locked`."""
    pid = ProjectId(project_id)
    request.app.state.control_plane.project_config.get_project(pid)  # 404 if absent
    return request.app.state.backend.open_project_backend(pid)


def map_backend_or_none(request: Request, project_id: UUID) -> Any:
    """The per-project backend while its rows are the published map's, else ``None``:
    a worker owns the database, or a data preparation has begun and is not settled, so
    the rows may be the next version's."""
    plane = request.app.state.control_plane
    pid = ProjectId(project_id)
    if project_db_locked(request, project_id) or unsettled_preparation(
        plane, pid, resolve_current_map_generation(plane, pid)
    ):
        return None
    return open_project_backend_or_404(request, project_id)


def assert_not_busy(request: Request, project_id: UUID | None = None) -> None:
    """``ProjectInUseError`` (→ 409) unless nothing is running.

    ``project_id=None`` asks the system-wide question — the cross-project
    cleanups (download cache, scratch, all indicator results, factory reset)
    must refuse while *any* workflow is live, not just one project's.

    ONE signal, not four. The control plane is the ledger production actually
    writes; the legacy DuckDB ``runs`` table has had no INSERT path since the
    workflow cutover, so consulting it could only ever produce a false positive
    from a pre-cutover row. The cross-process lease is the other half of the
    answer, but it is checked where it cannot be forgotten — underneath
    ``open_project_connection`` and inside ``_exclusive_project_files`` — rather
    than duplicated here, where it would be stale by the time we acted on it.
    This is the polite half: a specific, honest 409 naming the workflow, so the
    UI can say what to wait for instead of "something is running".

    Filtering ``list_non_terminal_workflows`` rather than calling
    ``find_active_workflow(project_id, "")`` also answers for scenario-scoped
    workflows, which the baseline-only ``scenario_key=""`` lookup could not see.
    """
    from ghsci.storage.interfaces.project_config import ProjectInUseError

    plane = request.app.state.control_plane
    active = plane.workflow.list_non_terminal_workflows()
    if project_id is not None:
        active = [w for w in active if w.project_id == str(project_id)]
    if not active:
        return
    workflow = active[0]
    phase = _in_flight_phase(plane, workflow.id)
    raise ProjectInUseError(
        workflow.project_id,
        reason=f"workflow {workflow.id} is {workflow.status}"
        + (f" (phase {phase.phase_key} {phase.status})" if phase else ""),
    )
