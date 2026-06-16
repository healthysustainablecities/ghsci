"""Shared guard for routes that read a per-project DuckDB.

An apply runs in a worker subprocess that holds the project DB **read-write
exclusively** (DuckDB single-writer). So every route that opens the project DB
must FIRST check for an in-flight apply and bail with ``pipeline_running`` rather
than colliding with the worker's lock (which raises ``DbLockedError``). Centralised
here so no reader forgets the guard — the layers routes use it, and so must any
new project-DB reader (e.g. the current-region endpoint).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import Request

from ghsci.storage.ids import ProjectId


def apply_in_flight_run(request: Request, project_id: UUID) -> Any:
    """The in-flight (pending/running) apply ``RunRow`` for the project, or
    ``None``. While set, the worker owns the project DB exclusively, so the API
    must NOT open it (``open_project_backend`` would raise ``DbLockedError``)."""
    backend = request.app.state.backend
    return backend.run.find_in_flight(ProjectId(project_id), None)


def open_project_backend_or_404(request: Request, project_id: UUID) -> Any:
    """Open the per-project backend; 404 (``UnknownProjectError``) if the project
    is absent. Callers MUST first check :func:`apply_in_flight_run`."""
    backend = request.app.state.backend
    pid = ProjectId(project_id)
    backend.project_config.get_project(pid)  # 404 if absent
    return backend.open_project_backend(pid)
