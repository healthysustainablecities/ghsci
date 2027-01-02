"""FastAPI dependency wiring for backend handles + shared route guards.

The project-DB reader guard (in-flight apply → ``pipeline_running``, then open
or 404) was copy-pasted across ~6 routes; ``ReadableProjectBackendDep`` is the
single injectable form, and ``require_project`` the ownership gate. The
``app.state`` handles (backend, DB gate, event bus, deployment, control plane)
get typed accessors too so handlers stop reaching into ``request.app.state``
directly.

Each guard is marked with the statuses it answers (``openapi.answers``): the
ownership gates 404, and every gate that waits on the DB gate can be refused
with its 503.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any
from uuid import UUID

import anyio
from fastapi import Depends, Request
from fastapi.concurrency import run_in_threadpool

from ghsci.api.analysis_state import AnalysisStateService
from ghsci.api.auth_dependencies import request_identity
from ghsci.api.db_gate import DbExecutionGate
from ghsci.api.errors import GeocoderUnavailableError
from ghsci.api.openapi import MUTATING_METHODS, answers
from ghsci.api.project_db import (
    ensure_project_readable,
    open_project_backend_or_404,
)
from ghsci.geocoding import GeocodingService
from ghsci.launch.gtfs_link_keys import GtfsLinkKeys
from ghsci.orchestration import OrchestrationEventBus
from ghsci.orchestration.worker_runner import WorkerSupervisor
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.project_config import (
    ProjectConfigRepository,
    UnknownProjectError,
)
from ghsci.storage.sqlite.backend import SqliteControlPlane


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
    """The control plane's ``ProjectConfigRepository``: the only project store."""
    return get_control_plane(request).project_config


ProjectConfigRepoDep = Annotated[
    ProjectConfigRepository, Depends(get_project_config_repo)
]


def get_backend(request: Request) -> GlobalBackend:
    """The global ``StorageBackend`` off ``app.state``."""
    backend: GlobalBackend = request.app.state.backend
    return backend


BackendDep = Annotated[GlobalBackend, Depends(get_backend)]


def get_maintenance_backend(request: Request) -> GlobalBackend:
    """Only for already-authorized admin services and durable background work.

    Not an authorization dependency: callers must retain their existing guards.
    Bare test/embedded apps have a single backend.
    """
    backend: GlobalBackend = getattr(
        request.app.state, "maintenance_backend", request.app.state.backend
    )
    return backend


def get_db_gate(request: Request) -> DbExecutionGate:
    """The per-app DuckDB execution gate off ``app.state`` (ghsci.api.db_gate)."""
    return request.app.state.db_gate  # type: ignore[no-any-return]


DbGateDep = Annotated[DbExecutionGate, Depends(get_db_gate)]


def get_analysis_state_service(request: Request) -> AnalysisStateService:
    """The analysis read model, wired to ``app.state``'s workflow control plane."""
    return AnalysisStateService(
        request.app.state.backend,
        get_control_plane(request),
        getattr(request.app.state, "phase_registry", None),
    )


AnalysisStateDep = Annotated[AnalysisStateService, Depends(get_analysis_state_service)]


_NO_LINK_KEYS = GtfsLinkKeys(None, None)


def get_gtfs_link_keys(request: Request) -> GtfsLinkKeys:
    """The keys of the projects' pasted timetable links, off ``app.state``. An app
    built by ``create_app`` alone (a test app) keeps none."""
    keys = getattr(request.app.state, "gtfs_link_keys", None)
    return keys if isinstance(keys, GtfsLinkKeys) else _NO_LINK_KEYS


GtfsLinkKeysDep = Annotated[GtfsLinkKeys, Depends(get_gtfs_link_keys)]


def get_deployment(request: Request) -> DeploymentConfig | None:
    """The ``DeploymentConfig`` off ``app.state``; ``None`` on an app built
    without one (``create_app`` alone: tests, documentation)."""
    return getattr(request.app.state, "deployment", None)


def get_control_plane(request: Request) -> SqliteControlPlane:
    """The workflow control plane off ``app.state`` (a ``create_app`` input)."""
    return request.app.state.control_plane  # type: ignore[no-any-return]


def get_geocoder(request: Request) -> GeocodingService:
    """The region geocoder: one injected on ``app.state`` (tests), else the
    deployment's, built once and kept there."""
    injected: GeocodingService | None = getattr(request.app.state, "geocoder", None)
    if injected is not None:
        return injected
    region_injected: GeocodingService | None = getattr(
        request.app.state, "region_geocoder", None
    )
    if region_injected is not None:
        return region_injected

    from ghsci.geocoding.provider import region_geocoder_from_deployment

    geocoder = region_geocoder_from_deployment(get_deployment(request))
    request.app.state.region_geocoder = geocoder
    return geocoder


# How long a lookup waits for its turn before it answers "busy, retry".
GEOCODER_WAIT_S = 2.0


async def run_with_geocoder[T](
    request: Request, fn: Callable[[GeocodingService], T]
) -> T:
    """Run ``fn(geocoder)`` on a worker thread, under the geocoder limiter.

    The only way a route reaches the geocoder. The wait for a turn is bounded
    and happens on the event loop, so waiting lookups hold no thread; the
    lookup itself is outside that bound, or a slow answer would be thrown away
    after the work was done.
    """
    limiter = request.app.state.geocoder_limiter
    try:
        with anyio.fail_after(GEOCODER_WAIT_S):
            await limiter.acquire()
    except TimeoutError:
        raise GeocoderUnavailableError(
            "Too many place lookups are running. Try again in a moment."
        ) from None
    try:
        return await run_in_threadpool(fn, get_geocoder(request))
    finally:
        limiter.release()


def get_event_bus(request: Request) -> OrchestrationEventBus:
    """The orchestration ``OrchestrationEventBus`` off ``app.state``."""
    bus: OrchestrationEventBus = request.app.state.event_bus
    return bus


EventBusDep = Annotated[OrchestrationEventBus, Depends(get_event_bus)]


@answers(503, methods=MUTATING_METHODS)
async def require_shared_maintenance_lease(request: Request) -> AsyncIterator[None]:
    """App-wide dependency: every mutating request (``POST/PUT/PATCH/DELETE``) holds a
    **shared** maintenance lease for its duration, so a factory reset's exclusive lease
    drains + blocks them. Reads take no lease. The factory-reset route is excluded (it
    takes the exclusive lease) — matched on the normalized path so the ``/reset/``
    redirect form can't slip through. Raises ``MaintenanceInProgressError`` (503, via
    the shared coordinator) when a reset is pending/in-flight."""
    # ``None`` only in a bare app that never set it.
    coordinator = getattr(request.app.state, "maintenance", None)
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

    identity = request_identity(request)
    if identity is None:
        return
    owner_id = getattr(record, "owner_id", None)
    if owner_id is None or owner_id != str(identity.user.id):
        raise UnknownProjectError(str(getattr(record, "id", "")))


def _owned_project(request: Request, project_id: UUID) -> Any:
    """The project record, 404 if it is absent or the caller does not own it."""
    record = get_control_plane(request).project_config.get_project(
        ProjectId(project_id)
    )
    _enforce_project_ownership(record, request)
    return record


@answers(404, 503)
async def require_project(project_id: UUID, request: Request) -> None:
    """A per-route ownership gate for ``{project_id}`` routes (§5.1).

    Read and write are the same owner-only rule today; a future sharing model
    would split them here. Attach it in the route decorator's
    ``dependencies=[...]`` so the body's own loading is unchanged; the guard
    resolves the project through the gate and 404s a non-owner before the
    handler runs. The structural coverage test (§5.1a) fails any
    ``{project_id}`` route that omits it.
    """

    # Disabled mode (and bare test apps): no identity resolved, nothing to
    # enforce — skip entirely so the guard is a true no-op and adds not even a
    # project existence pre-check.
    if request_identity(request) is None:
        return
    await get_db_gate(request).run(
        _owned_project, request, project_id, label="dep:require-project-write"
    )


async def _require_owner_of(
    request: Request, label: str, project_id_of: Callable[[Any], str | None]
) -> None:
    """Ownership for an indirect resource: ``project_id_of(control_plane)``
    resolves it to its project, which the caller must own.

    Resource-not-found and not-owned both become 404 (fail-closed, §5.1): a
    resource whose project the caller cannot see must be indistinguishable
    from one that does not exist. With no identity (``disabled`` mode) the
    gate is inert.
    """

    if request_identity(request) is None:
        return

    def _check() -> None:
        project_id = project_id_of(get_control_plane(request))
        if project_id is None:
            raise UnknownProjectError("")
        try:
            _owned_project(request, UUID(project_id))
        except UnknownProjectError as exc:
            # Not the project's id: the caller named a run, and must not learn
            # from the refusal that it exists, nor which project it belongs to.
            raise UnknownProjectError("") from exc

    await get_db_gate(request).run(_check, label=label)


@answers(404, 503)
async def require_incident_owner(incident_id: str, request: Request) -> None:
    """Ownership gate for ``/incidents/{id}`` (§5.1). The incidents table
    carries ``project_id`` directly."""

    def project_of(control: Any) -> str | None:
        try:
            project_id: str | None = control.incident.get(incident_id).project_id
        except (LookupError, NotFoundError) as exc:
            raise UnknownProjectError("") from exc
        return project_id

    await _require_owner_of(request, "dep:require-incident-owner", project_of)


@answers(404, 503)
async def require_workflow_run_owner(workflow_run_id: UUID, request: Request) -> None:
    """Ownership gate for ``/workflow-runs/{id}`` (§5.1). Typed like
    :func:`require_run_owner`, for the same reason."""

    def project_of(control: Any) -> str | None:
        row = control.workflow.get_workflow(str(workflow_run_id))
        return row.project_id if row is not None else None

    await _require_owner_of(request, "dep:require-workflow-run-owner", project_of)


@answers(404, 503)
async def require_run_owner(run_id: UUID, request: Request) -> None:
    """Ownership gate for ``/runs/{run_id}/…`` (§5.1). A run id is a workflow run
    id, or the id of one of its phases: the failure view asks for the diagnostics
    of the phase that failed (``last_failed_phase_run_id``).

    Typed as the routes type it, so a malformed id is the 400 they answer: as a
    ``str`` it reached the control plane's UUID parse, a 500."""

    def project_of(control: Any) -> str | None:
        row = control.workflow.get_workflow(str(run_id))
        if row is None:
            phase = control.workflow.get_phase(str(run_id))
            if phase is not None:
                row = control.workflow.get_workflow(phase.workflow_run_id)
        return row.project_id if row is not None else None

    await _require_owner_of(request, "dep:require-run-owner", project_of)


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
    ensure_project_readable(request, project_id)

    def _open() -> Any:
        # Ownership first (§5): a non-owner must 404 without the per-project DB
        # ever being opened.
        _owned_project(request, project_id)
        return open_project_backend_or_404(request, project_id)

    return await get_db_gate(request).run(_open, label="dep:open-readable")


ReadableProjectBackendDep = Annotated[Any, Depends(open_readable_project_backend)]
