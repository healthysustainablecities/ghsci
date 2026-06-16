"""FastAPI dependency wiring for backend handles + shared route guards.

The project-DB reader guard (in-flight apply → ``pipeline_running``, then open
or 404) was copy-pasted across ~6 routes; ``ReadableProjectBackendDep`` is the
single injectable form. ``ProjectDep`` is the load-or-404 existence check. The
``app.state`` handles (backend / event bus / deployment) get typed accessors too
so handlers stop reaching into ``request.app.state`` directly.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Request

from ghsci.api.errors import PipelineRunningError
from ghsci.api.project_db import apply_in_flight_run, open_project_backend_or_404
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import ProjectConfigRepository


def get_project_config_repo(request: Request) -> ProjectConfigRepository:
    """Pull the ``ProjectConfigRepository`` off ``app.state.backend``."""
    return request.app.state.backend.project_config  # type: ignore[no-any-return]


ProjectConfigRepoDep = Annotated[
    ProjectConfigRepository, Depends(get_project_config_repo)
]


def get_backend(request: Request) -> Any:
    """The global ``StorageBackend`` off ``app.state``."""
    return request.app.state.backend


BackendDep = Annotated[Any, Depends(get_backend)]


def get_event_bus(request: Request) -> Any:
    """The orchestration ``OrchestrationEventBus`` off ``app.state``."""
    return request.app.state.event_bus


EventBusDep = Annotated[Any, Depends(get_event_bus)]


def get_deployment(request: Request) -> Any:
    """The ``DeploymentConfig`` off ``app.state`` (``None`` in minimal apps)."""
    return getattr(request.app.state, "deployment", None)


DeploymentDep = Annotated[Any, Depends(get_deployment)]


def load_project_or_404(project_id: UUID, request: Request) -> Any:
    """The project record for ``project_id``, or RFC-9457 404 if absent.

    Use for existence checks that do NOT open the per-project DB.
    """
    return request.app.state.backend.project_config.get_project(ProjectId(project_id))


ProjectDep = Annotated[Any, Depends(load_project_or_404)]


def open_readable_project_backend(project_id: UUID, request: Request) -> Any:
    """Guard against an in-flight apply (→ ``pipeline_running``), then open the
    per-project backend (→ 404 if the project is absent).

    The single dependency every project-DB **reader** route should inject. While
    an apply is in flight the worker holds the DB read-write exclusively, so the
    API must not open it (that would raise ``DbLockedError``). Routes that need
    to RENDER the in-flight state instead of erroring (e.g. the layers manifest's
    "building" response) keep calling ``apply_in_flight_run`` directly.
    """
    if apply_in_flight_run(request, project_id) is not None:
        raise PipelineRunningError(str(project_id))
    return open_project_backend_or_404(request, project_id)


ReadableProjectBackendDep = Annotated[Any, Depends(open_readable_project_backend)]
