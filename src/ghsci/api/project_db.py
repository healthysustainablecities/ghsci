"""Shared helpers for routes that touch a per-project DuckDB.

The app keeps each per-project DuckDB to a SINGLE writer at any instant, composing
DuckDB's two documented concurrency patterns:

- **Steady state (idle + indicator/report computes):** the API process is the sole
  in-process owner; DuckDB MVCC serves the API's reads concurrently with the
  in-process compute's writes. So a project-DB READ is always fine here.
- **Isolated ingest (apply):** a cross-process mutex handoff — the API releases its
  handle (``close_project_backend``) before spawning a crash-isolated subprocess
  that opens the file read-write; DuckDB then blocks any cross-process open, so the
  API genuinely cannot read until the subprocess exits.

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
currently executing phase. Workflow phases never create legacy run rows, so the
old ``backend.run.find_in_flight`` probe was blind to exactly the work this
module exists to describe.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import Request

from ghsci.storage.ids import ProjectId


def executing_phase(request: Request, project_id: UUID) -> Any:
    """The active workflow's currently executing ``PhaseRunRow``, or ``None``.

    Use this when the *phase kind* matters (the layers manifest reports data
    preparation as "building" but an indicator compute as "computing"). For
    deciding whether a READ must wait, use :func:`project_db_locked` — an
    in-process compute is in flight but does NOT lock the file against reads.
    """
    plane = getattr(request.app.state, "control_plane", None)
    if plane is None:
        return None
    active = plane.workflow.find_active_workflow(str(project_id), "")
    if active is None:
        return None
    return next(
        (
            phase
            for phase in plane.workflow.list_phases(active.id)
            if phase.status in ("ready", "running", "cancelling")
        ),
        None,
    )


def project_db_locked(request: Request, project_id: UUID) -> bool:
    """True iff a **subprocess** currently holds the per-project DuckDB read-write
    — the only case where the file is locked against the API's reads (DuckDB blocks
    a cross-process open while another process holds read-write; verified).

    A spawned worker is tracked by phase-run id by the ``WorkerSupervisor``
    (``app.state.worker_supervisor``); a tracked run owns the file
    cross-process. In-process phases (indicator/report computes) share the
    API's own connection, so DuckDB MVCC serves reads fine → returns ``False``.
    **Project-DB readers guard on this**, so they serve during an in-process
    compute and wait only during ingest.
    """
    phase = executing_phase(request, project_id)
    if phase is None:
        return False
    return bool(request.app.state.worker_supervisor.is_tracked(UUID(phase.id)))


def open_project_backend_or_404(request: Request, project_id: UUID) -> Any:
    """Open the per-project backend; 404 (``UnknownProjectError``) if the project
    is absent. Readers MUST first check :func:`project_db_locked`."""
    backend = request.app.state.backend
    pid = ProjectId(project_id)
    backend.project_config.get_project(pid)  # 404 if absent
    return backend.open_project_backend(pid)


def assert_no_active_workflow(request: Request, project_id: UUID) -> None:
    """``ProjectInUseError`` (→ 409) when a workflow is active for the project.

    The check the frozen legacy ledger cannot make: workflow phases never
    create legacy run rows, so destructive operations guarded only by
    ``find_in_flight`` would happily wipe a project mid-build.
    """
    from ghsci.storage.interfaces.project_config import ProjectInUseError

    plane = getattr(request.app.state, "control_plane", None)
    if plane is None:
        return
    if plane.workflow.find_active_workflow(str(project_id), "") is not None:
        raise ProjectInUseError(str(project_id))
