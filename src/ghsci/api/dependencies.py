"""FastAPI dependency wiring for backend handles + shared route guards.

The project-DB reader guard (in-flight apply → ``pipeline_running``, then open
or 404) was copy-pasted across ~6 routes; ``ReadableProjectBackendDep`` is the
single injectable form. ``ProjectDep`` is the load-or-404 existence check. The
``app.state`` handles (backend / event bus / deployment) get typed accessors too
so handlers stop reaching into ``request.app.state`` directly.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Request

from ghsci.api.db_gate import DbExecutionGate
from ghsci.api.errors import PipelineRunningError
from ghsci.api.maintenance_coordinator import MaintenanceCoordinator
from ghsci.api.project_db import open_project_backend_or_404, project_db_locked
from ghsci.orchestration.worker_runner import WorkerSupervisor
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import ProjectConfigRepository

#: Mutating HTTP methods that take a shared maintenance lease (reads take none).
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
#: The factory-reset route, EXCLUDED from the shared lease — it takes the exclusive
#: lease itself. Compared against the normalized path so the ``/reset/`` redirect
#: form can't bypass the exclusion.
_FACTORY_RESET_PATH = "/api/v1/system/reset"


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


def get_db_gate(request: Request) -> DbExecutionGate:
    """The per-app DuckDB execution gate off ``app.state`` (ghsci.api.db_gate)."""
    return request.app.state.db_gate  # type: ignore[no-any-return]


DbGateDep = Annotated[DbExecutionGate, Depends(get_db_gate)]


def get_event_bus(request: Request) -> Any:
    """The orchestration ``OrchestrationEventBus`` off ``app.state``."""
    return request.app.state.event_bus


EventBusDep = Annotated[Any, Depends(get_event_bus)]


def get_maintenance_coordinator(request: Request) -> MaintenanceCoordinator | None:
    """The shared/exclusive maintenance coordinator off ``app.state`` (``None`` only
    in a bare app that never set it)."""
    return getattr(request.app.state, "maintenance", None)


async def require_shared_maintenance_lease(request: Request) -> AsyncIterator[None]:
    """App-wide dependency: every mutating request (``POST/PUT/PATCH/DELETE``) holds a
    **shared** maintenance lease for its duration, so a factory reset's exclusive lease
    drains + blocks them. Reads take no lease. The factory-reset route is excluded (it
    takes the exclusive lease) — matched on the normalized path so the ``/reset/``
    redirect form can't slip through. Raises ``MaintenanceInProgressError`` (503, via
    the shared coordinator) when a reset is pending/in-flight."""
    coordinator = get_maintenance_coordinator(request)
    normalized = request.url.path.rstrip("/") or "/"
    if (
        coordinator is None
        or request.method not in _MUTATING_METHODS
        or normalized == _FACTORY_RESET_PATH
    ):
        yield
        return
    async with coordinator.shared():
        yield


def get_deployment(request: Request) -> Any:
    """The ``DeploymentConfig`` off ``app.state`` (``None`` in minimal apps)."""
    return getattr(request.app.state, "deployment", None)


DeploymentDep = Annotated[Any, Depends(get_deployment)]


def get_worker_supervisor(request: Request) -> WorkerSupervisor:
    """The ``WorkerSupervisor`` (apply-worker lifecycle owner) off ``app.state``."""
    supervisor: WorkerSupervisor = request.app.state.worker_supervisor
    return supervisor


WorkerSupervisorDep = Annotated[WorkerSupervisor, Depends(get_worker_supervisor)]


def get_lineage_emitter(request: Request) -> Any:
    """The OpenLineage emitter off ``app.state``."""
    return request.app.state.lineage_emitter


LineageEmitterDep = Annotated[Any, Depends(get_lineage_emitter)]


async def load_project_or_404(project_id: UUID, request: Request) -> Any:
    """The project record for ``project_id``, or RFC-9457 404 if absent.

    Use for existence checks that do NOT open the per-project DB.
    """
    gate = request.app.state.db_gate
    return await gate.run(
        lambda: request.app.state.backend.project_config.get_project(
            ProjectId(project_id)
        ),
        label="dep:load-project",
    )


ProjectDep = Annotated[Any, Depends(load_project_or_404)]


async def open_readable_project_backend(project_id: UUID, request: Request) -> Any:
    """Guard against an in-flight INGEST (→ ``pipeline_running``), then open the
    per-project backend (→ 404 if the project is absent).

    The single dependency every project-DB **reader** route should inject. Reads
    are blocked only while a SUBPROCESS (an apply ingest) holds the file read-write
    cross-process — DuckDB then can't be opened by the API. An in-process compute
    (indicator/report) shares the API connection (MVCC), so reads are served
    normally. Routes that need the run's KIND to render in-flight state (e.g. the
    layers manifest's "building" response) call ``in_flight_run`` directly.
    """
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))
    gate = request.app.state.db_gate
    return await gate.run(
        lambda: open_project_backend_or_404(request, project_id),
        label="dep:open-readable",
    )


ReadableProjectBackendDep = Annotated[Any, Depends(open_readable_project_backend)]
