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
holds the file), NOT on :func:`in_flight_run` (any-kind) — an in-process compute
must not block reads. Centralised here so no reader forgets the rule.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import Request

from ghsci.storage.ids import ProjectId


def in_flight_run(request: Request, project_id: UUID) -> Any:
    """The in-flight (pending/running) ``RunRow`` for the project — of ANY kind
    (apply, indicator_computation, report_generation) — or ``None``. Use this when you need the
    run's *kind* (e.g. the layers manifest reports an apply as "building" but an
    indicator run as "computing"). For deciding whether a READ must wait, use
    :func:`project_db_locked` instead — an in-process compute is in flight but does
    NOT lock the file against reads."""
    backend = request.app.state.backend
    return backend.run.find_in_flight(ProjectId(project_id), None)


def project_db_locked(request: Request, project_id: UUID) -> bool:
    """True iff a **subprocess** currently holds the per-project DuckDB read-write
    — the only case where the file is locked against the API's reads (DuckDB blocks
    a cross-process open while another process holds read-write; verified).

    A spawned worker is tracked by run id by the ``WorkerSupervisor``
    (``app.state.worker_supervisor``) — an apply, the ingest mutex-handoff path; a
    tracked run owns the file cross-process. In-process runs (indicator/report
    computes) share the API's own connection, so DuckDB MVCC serves reads fine →
    returns ``False``. **Project-DB readers guard on this**, so they serve during
    an in-process compute and 409 only during ingest."""
    run = in_flight_run(request, project_id)
    if run is None:
        return False
    return bool(request.app.state.worker_supervisor.is_tracked(run.id))


def open_project_backend_or_404(request: Request, project_id: UUID) -> Any:
    """Open the per-project backend; 404 (``UnknownProjectError``) if the project
    is absent. Readers MUST first check :func:`project_db_locked`."""
    backend = request.app.state.backend
    pid = ProjectId(project_id)
    backend.project_config.get_project(pid)  # 404 if absent
    return backend.open_project_backend(pid)
