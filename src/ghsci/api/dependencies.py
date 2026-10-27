"""FastAPI dependency wiring for backend handles + shared route guards.

The project-DB reader guard (in-flight apply → ``pipeline_running``, then open
or 404) was copy-pasted across ~6 routes; ``ReadableProjectBackendDep`` is the
single injectable form. ``ProjectDep`` is the load-or-404 existence check. The
``app.state`` handles (backend / event bus / deployment) get typed accessors too
so handlers stop reaching into ``request.app.state`` directly.

Each guard is marked with the statuses it answers (``openapi.answers``): the
ownership gates 404, and every gate that waits on the DB gate can be refused
with its 503.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Request

from ghsci.api.analysis_state import AnalysisStateService
from ghsci.api.db_gate import DbExecutionGate
from ghsci.api.errors import PipelineRunningError
from ghsci.api.maintenance_coordinator import MaintenanceCoordinator
from ghsci.api.openapi import MUTATING_METHODS, answers
from ghsci.api.project_db import open_project_backend_or_404, project_db_locked
from ghsci.launch.gtfs_link_keys import GtfsLinkKeys
from ghsci.orchestration.worker_runner import WorkerSupervisor
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import (
    ProjectConfigRepository,
    UnknownProjectError,
)


def exclusive_maintenance_endpoint(func: Any) -> Any:
    """Mark a route that owns the coordinator's exclusive lease itself. The
    lease refuses with 503 while another maintenance operation holds it."""

    func.__ghsci_exclusive_maintenance__ = True
    return answers(503)(func)


def admission_exempt_endpoint(func: Any) -> Any:
    """Mark a route that must still work while a DEPLOY is draining.

    Only for requests that REDUCE in-flight work. The drain waits for the run
    to end while the marker refuses the cancel that would end it, and nothing
    breaks that but the 15-minute timeout. Such a route still takes a shared
    lease and is still refused by a factory reset's exclusive lease.
    """

    func.__ghsci_admission_exempt__ = True
    return func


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


def get_analysis_state_service(request: Request) -> AnalysisStateService:
    """The analysis read model, wired to ``app.state``'s workflow control plane."""
    return AnalysisStateService.from_plane(
        request.app.state.backend,
        getattr(request.app.state, "control_plane", None),
        getattr(request.app.state, "phase_registry", None),
    )


AnalysisStateDep = Annotated[AnalysisStateService, Depends(get_analysis_state_service)]


_NO_LINK_KEYS = GtfsLinkKeys(None, None)


def get_gtfs_link_keys(request: Request) -> GtfsLinkKeys:
    """The keys of the projects' pasted timetable links, off ``app.state``. An app
    built without a control plane (a test app) keeps none."""
    keys = getattr(request.app.state, "gtfs_link_keys", None)
    return keys if isinstance(keys, GtfsLinkKeys) else _NO_LINK_KEYS


GtfsLinkKeysDep = Annotated[GtfsLinkKeys, Depends(get_gtfs_link_keys)]


def get_event_bus(request: Request) -> Any:
    """The orchestration ``OrchestrationEventBus`` off ``app.state``."""
    return request.app.state.event_bus


EventBusDep = Annotated[Any, Depends(get_event_bus)]


def get_maintenance_coordinator(request: Request) -> MaintenanceCoordinator | None:
    """The shared/exclusive maintenance coordinator off ``app.state`` (``None`` only
    in a bare app that never set it)."""
    return getattr(request.app.state, "maintenance", None)


@answers(503, methods=MUTATING_METHODS)
async def require_shared_maintenance_lease(request: Request) -> AsyncIterator[None]:
    """App-wide dependency: every mutating request (``POST/PUT/PATCH/DELETE``) holds a
    **shared** maintenance lease for its duration, so a factory reset's exclusive lease
    drains + blocks them. Reads take no lease. The factory-reset route is excluded (it
    takes the exclusive lease) — matched on the normalized path so the ``/reset/``
    redirect form can't slip through. Raises ``MaintenanceInProgressError`` (503, via
    the shared coordinator) when a reset is pending/in-flight."""
    coordinator = get_maintenance_coordinator(request)
    endpoint = request.scope.get("endpoint")
    if (
        coordinator is None
        or request.method not in MUTATING_METHODS
        or bool(getattr(endpoint, "__ghsci_exclusive_maintenance__", False))
    ):
        yield
        return
    async with coordinator.shared(
        ignore_admission=bool(getattr(endpoint, "__ghsci_admission_exempt__", False))
    ):
        yield


def get_worker_supervisor(request: Request) -> WorkerSupervisor:
    """The ``WorkerSupervisor`` (apply-worker lifecycle owner) off ``app.state``."""
    supervisor: WorkerSupervisor = request.app.state.worker_supervisor
    return supervisor


WorkerSupervisorDep = Annotated[WorkerSupervisor, Depends(get_worker_supervisor)]


def _enforce_project_ownership(record: Any, request: Request) -> None:
    """Fail-closed 404 unless the caller owns ``record`` (21_MULTI_USER.md §5).

    No identity on the request means ``disabled`` mode (legacy shared access)
    — the check is skipped. Otherwise a non-owner, or a project whose
    ``owner_id`` is NULL (unadopted), is **404, not 403**: 403 would leak that
    the project exists. ``get_project`` already loaded ``owner_id``, so this
    is a comparison on data in hand — zero extra queries.
    """

    identity = getattr(request.state, "identity", None)
    if identity is None:
        return
    owner_id = getattr(record, "owner_id", None)
    if owner_id is None or owner_id != str(identity.user.id):
        raise UnknownProjectError(str(getattr(record, "id", "")))


@answers(404, 503)
async def load_project_or_404(project_id: UUID, request: Request) -> Any:
    """The project record for ``project_id``, or RFC-9457 404 if absent — or if
    the caller does not own it (§5, fail-closed).

    Use for existence checks that do NOT open the per-project DB.
    """
    gate = request.app.state.db_gate

    def _load() -> Any:
        record = request.app.state.backend.project_config.get_project(
            ProjectId(project_id)
        )
        _enforce_project_ownership(record, request)
        return record

    return await gate.run(_load, label="dep:load-project")


ProjectDep = Annotated[Any, Depends(load_project_or_404)]


def require_project(access: str) -> Any:
    """A per-route ownership gate for ``{project_id}`` routes (§5.1).

    ``access`` is ``"read"`` or ``"write"`` — the same owner-only rule today,
    the seam a future sharing model would widen. Attach it in the route
    decorator's ``dependencies=[...]`` so the body's own loading is unchanged;
    the guard resolves the project through the gate and 404s a non-owner
    before the handler runs. The structural coverage test (§5.1a) fails any
    ``{project_id}`` route that omits it.
    """

    @answers(404, 503)
    async def _guard(project_id: UUID, request: Request) -> None:
        # Disabled mode (and bare test apps): no identity resolved, nothing to
        # enforce — skip entirely so the guard is a true no-op and adds not
        # even a project existence pre-check.
        if getattr(request.state, "identity", None) is None:
            return
        gate = request.app.state.db_gate

        def _check() -> None:
            record = request.app.state.backend.project_config.get_project(
                ProjectId(project_id)
            )
            _enforce_project_ownership(record, request)

        await gate.run(_check, label=f"dep:require-project-{access}")

    _guard.__name__ = "require_project"
    return _guard


def _enforce_owner_of_project_id(project_id: str | None, request: Request) -> None:
    """Ownership for an indirect resource that resolved to ``project_id``.

    Resource-not-found and not-owned both become 404 (fail-closed, §5.1): a
    resource whose project the caller cannot see must be indistinguishable
    from one that does not exist.
    """

    identity = getattr(request.state, "identity", None)
    if identity is None:
        return
    if project_id is None:
        raise UnknownProjectError("")
    record = request.app.state.backend.project_config.get_project(
        ProjectId(UUID(project_id))
    )
    _enforce_project_ownership(record, request)


def _no_identity(request: Request) -> bool:
    """True in ``disabled`` mode (and bare test apps): no session resolved, so
    the indirect ownership gates are inert — they must not even touch the
    control plane, which those apps do not attach."""

    return getattr(request.state, "identity", None) is None


@answers(404, 503)
async def require_incident_owner(incident_id: str, request: Request) -> None:
    """Ownership gate for ``/incidents/{id}`` (§5.1). The incidents table
    carries ``project_id`` directly."""

    if _no_identity(request):
        return
    gate = request.app.state.db_gate

    def _check() -> None:
        control = request.app.state.control_plane
        try:
            incident = control.incident.get(incident_id)
        except LookupError as exc:
            raise UnknownProjectError("") from exc
        _enforce_owner_of_project_id(incident.project_id, request)

    await gate.run(_check, label="dep:require-incident-owner")


@answers(404, 503)
async def require_workflow_run_owner(workflow_run_id: str, request: Request) -> None:
    """Ownership gate for ``/workflow-runs/{id}`` (§5.1)."""

    if _no_identity(request):
        return
    gate = request.app.state.db_gate

    def _check() -> None:
        control = request.app.state.control_plane
        row = control.workflow.get_workflow(workflow_run_id)
        _enforce_owner_of_project_id(
            row.project_id if row is not None else None, request
        )

    await gate.run(_check, label="dep:require-workflow-run-owner")


@answers(404, 503)
async def require_run_owner(run_id: UUID, request: Request) -> None:
    """Ownership gate for ``/runs/{run_id}/…`` (§5.1). A run id is a workflow run
    id, or the id of one of its phases: the failure view asks for the diagnostics
    of the phase that failed (``last_failed_phase_run_id``).

    Typed as the routes type it, so a malformed id is the 400 they answer: as a
    ``str`` it reached the control plane's UUID parse, a 500."""

    if _no_identity(request):
        return
    gate = request.app.state.db_gate

    def _check() -> None:
        control = request.app.state.control_plane
        row = control.workflow.get_workflow(str(run_id))
        if row is None:
            phase = control.workflow.get_phase(str(run_id))
            if phase is not None:
                row = control.workflow.get_workflow(phase.workflow_run_id)
        _enforce_owner_of_project_id(
            row.project_id if row is not None else None, request
        )

    await gate.run(_check, label="dep:require-run-owner")


@answers(404, 409, 503)
async def open_readable_project_backend(project_id: UUID, request: Request) -> Any:
    """Guard against an in-flight INGEST (→ ``pipeline_running``), then open the
    per-project backend (→ 404 if the project is absent).

    The single dependency every project-DB **reader** route should inject. Reads
    are blocked only while a worker SUBPROCESS owns the database against them
    (:func:`~ghsci.api.project_db.project_db_locked`): any worker on DuckDB, only
    data preparation on Postgres. An in-process compute shares the API connection
    (MVCC), so reads are served normally. Routes that need the phase's KIND to render in-flight state (e.g. the
    layers manifest's "building" response) call ``executing_phase`` directly.
    """
    if project_db_locked(request, project_id):
        raise PipelineRunningError(str(project_id))
    gate = request.app.state.db_gate

    def _open() -> Any:
        # Ownership first (§5): a non-owner must 404 without the per-project DB
        # ever being opened.
        record = request.app.state.backend.project_config.get_project(
            ProjectId(project_id)
        )
        _enforce_project_ownership(record, request)
        return open_project_backend_or_404(request, project_id)

    return await gate.run(_open, label="dep:open-readable")


ReadableProjectBackendDep = Annotated[Any, Depends(open_readable_project_backend)]
