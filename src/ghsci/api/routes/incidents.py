"""Incident and run-diagnostics endpoints.

Four routes, and the important property of three of them is what they do *not*
require:

- ``GET /api/v1/incidents/{incident_id}``
- ``GET /api/v1/runs/{run_id}/incidents``
- ``GET /api/v1/runs/{run_id}/diagnostics``
- ``GET /api/v1/projects/{project_id}/incidents``

**None of the run-keyed routes read a ``runs`` row to answer.** ``reset_project``
is the recovery action for the failures these incidents describe, and it deletes
``runs`` and ``tasks`` while incidents survive by design (no SQL foreign key ties
them). A route that 404'd on a missing run would go blind at exactly the moment
the user needs it. ``/diagnostics`` therefore *degrades*: ``run_available:
false`` plus whatever the incidents table still knows.

**No endpoint serves the raw worker log.** These routers are owner-scoped
(``run_scoped`` / ``project_scoped`` / ``incident_scoped`` in ``app.py``), and
with authentication disabled they are readable by anyone who can reach the
API. Either way, every field served below was redacted at persistence time
(``ghsci.redaction``); an unredacted native log stream is a different thing
entirely and stays on disk, reachable only through the support bundle.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.dependencies import get_control_plane, get_db_gate
from ghsci.api.pagination import (
    DEFAULT_PAGE_SIZE,
    InvalidCursorError,
    PageEnvelope,
    PageSize,
    PageToken,
    decode_cursor,
    encode_cursor,
    link_next,
)
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId, RunId
from ghsci.storage.interfaces.incident import FailureSeverity, IncidentRecord

incidents_router = APIRouter(prefix="/api/v1/incidents", tags=["incidents"])
run_incidents_router = APIRouter(prefix="/api/v1/runs", tags=["incidents"])
project_incidents_router = APIRouter(prefix="/api/v1/projects", tags=["incidents"])

_UNKNOWN_CODE = "unknown_error"


class IncidentResponse(BaseModel):
    """One persisted incident, as served.

    Fields are listed explicitly rather than reflected off ``IncidentRecord``:
    this model *is* the exposure boundary. Adding a column to the incidents
    table should not silently publish it on an unauthenticated endpoint, so the
    decision to serve a field is made here, once, in the open.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    project_id: str
    run_id: str | None
    task_id: str | None
    occurred_at: datetime
    severity: FailureSeverity
    error_code: str
    error_subtype: str | None
    component: str
    operation: str
    user_message: str
    technical_summary: str
    retryable: bool
    database_invalidated: bool
    code_version: str
    runtime_versions: dict[str, str]
    diagnostic_context: dict[str, Any]
    log_artifact_uri: str | None
    created_at: datetime

    @classmethod
    def from_record(cls, record: IncidentRecord) -> IncidentResponse:
        return cls(
            id=record.id,
            project_id=record.project_id,
            run_id=record.run_id,
            task_id=record.task_id,
            occurred_at=record.occurred_at,
            severity=record.severity,
            error_code=record.error_code,
            error_subtype=record.error_subtype,
            component=record.component,
            operation=record.operation,
            user_message=record.user_message,
            technical_summary=record.technical_summary,
            retryable=record.retryable,
            database_invalidated=record.database_invalidated,
            code_version=record.code_version,
            runtime_versions=dict(record.runtime_versions),
            diagnostic_context=dict(record.diagnostic_context),
            log_artifact_uri=record.log_artifact_uri,
            created_at=record.created_at,
        )


class FailedStep(BaseModel):
    """One failed task, already joined to the incident that explains it.

    The join is done server-side because the fallback rule is not something a
    client should have to reimplement: a failed task without its own incident
    (a worker crash fails several tasks at once, and only one run-scoped
    incident describes why) falls back to the run root.
    """

    model_config = ConfigDict(extra="forbid")

    task_id: str
    node_ref: str
    """Raw ``<provider>.<role>.<steps>`` reference. Deliberately not a display
    label — step naming lives in the frontend's ``pipelineSteps`` module and
    duplicating it here would create a second place for it to drift."""

    incident_id: str | None
    error_code: str
    error_subtype: str | None
    severity: FailureSeverity | None
    retryable: bool
    database_invalidated: bool
    user_message: str
    technical_summary: str
    from_run_root: bool
    """True when this step is described by the run's root incident rather than
    one of its own. Lets the UI present a single shared cause once instead of
    repeating it under every step it took down."""


class RunDiagnosticsResponse(BaseModel):
    """Everything the failure UI needs for one run, in one request."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    run_available: bool
    """False once ``reset_project`` removed the run row. The incidents below are
    still authoritative — they outlive the run by design."""

    run_status: str | None
    run_error: str | None
    root_incident: IncidentResponse | None
    failed_steps: list[FailedStep]
    incident_count: int


def _backend(request: Request) -> Any:
    return request.app.state.backend


def _failed_steps(
    tasks: Iterable[Any], records: list[IncidentRecord], root: IncidentRecord | None
) -> list[FailedStep]:
    """The run's failed tasks, each with its own incident, else the run's root.

    Cascade "skipped" tasks are excluded deliberately: they never ran, so
    presenting them as failures would bury the one step that actually broke.
    """
    by_task = {r.task_id: r for r in records if r.task_id is not None}
    return [
        _failed_step(task, by_task.get(str(task.id)) or root)
        for task in tasks
        if task.status == "failed"
    ]


def _failed_step(task: Any, incident: IncidentRecord | None) -> FailedStep:
    if incident is None:
        # A failed task with no incident at all: a run recorded before incidents
        # existed. Nothing is known about the database's condition, so this maps
        # to the UI's "unknown" presentation — which hides Retry.
        return FailedStep(
            task_id=str(task.id),
            node_ref=task.node_ref,
            incident_id=None,
            error_code=_UNKNOWN_CODE,
            error_subtype=None,
            severity=None,
            retryable=False,
            database_invalidated=False,
            user_message="This step failed.",
            technical_summary=task.error or "",
            from_run_root=False,
        )
    return FailedStep(
        task_id=str(task.id),
        node_ref=task.node_ref,
        incident_id=incident.id,
        error_code=incident.error_code,
        error_subtype=incident.error_subtype,
        severity=incident.severity,
        retryable=incident.retryable,
        database_invalidated=incident.database_invalidated,
        user_message=incident.user_message,
        technical_summary=incident.technical_summary,
        from_run_root=incident.task_id != str(task.id),
    )


@incidents_router.get("/{incident_id}", status_code=status.HTTP_200_OK)
async def get_incident(incident_id: UUID, request: Request) -> IncidentResponse:
    def _get() -> IncidentResponse:
        record = _backend(request).incident.get(str(incident_id))
        return IncidentResponse.from_record(record)

    return await get_db_gate(request).run(_get, label="incidents:get")


@run_incidents_router.get("/{run_id}/incidents", status_code=status.HTTP_200_OK)
async def list_run_incidents(
    run_id: UUID,
    request: Request,
    response: Response,
    limit: PageSize = DEFAULT_PAGE_SIZE,
    page_token: PageToken = None,
) -> PageEnvelope[IncidentResponse]:
    """Newest first, paged on the same keyset as a project's incidents. Does
    **not** touch the ``runs`` table — see the module docstring; a reset removes
    the run and keeps the incidents.

    The page is cut here, over the run's whole list: a run records at most an
    incident per step, so the repository keeps the one read this route shares
    with ``/diagnostics``.
    """
    before = _cursor_to_keyset(page_token) if page_token is not None else None

    def _list() -> PageEnvelope[IncidentResponse]:
        records = _backend(request).incident.list_for_run(str(run_id))
        if before is not None:
            records = [r for r in records if _keyset(r) < before]
        page = records[:limit]
        return PageEnvelope[IncidentResponse](
            items=[IncidentResponse.from_record(r) for r in page],
            next_page_token=_page_token(page[-1]) if len(records) > limit else None,
        )

    envelope = await get_db_gate(request).run(_list, label="incidents:run")
    link_next(request, response, envelope.next_page_token)
    return envelope


@run_incidents_router.get("/{run_id}/diagnostics", status_code=status.HTTP_200_OK)
async def get_run_diagnostics(run_id: UUID, request: Request) -> RunDiagnosticsResponse:
    """The failure view for one run: root cause plus per-failed-step detail.

    Dual-read by id. A workflow phase's incidents and task rows live in the
    SQLite control plane (recorded against the phase run id); the legacy
    ledger's live in DuckDB. The id says which — a phase run never has a
    DuckDB run row — so one endpoint serves both and ``RunFailure`` keeps
    explaining failures across the cutover. Degrades rather than 404s when
    neither knows the id: the incidents are the durable part.
    """

    def _get() -> RunDiagnosticsResponse:
        backend = _backend(request)
        rid = RunId(run_id)
        try:
            run = backend.run.get(rid)
        except NotFoundError:
            run = None

        records = backend.incident.list_for_run(str(run_id))
        root = backend.incident.root_for_run(str(run_id))

        steps: list[FailedStep] = []
        run_status: str | None = run.status if run is not None else None
        run_error: str | None = run.error if run is not None else None
        run_available = run is not None
        if run is not None:
            steps = _failed_steps(backend.task.list_for_run(rid), records, root)
        else:
            plane = get_control_plane(request)
            phase = None if plane is None else plane.workflow.get_phase(str(run_id))
            if plane is not None and phase is not None:
                run_available = True
                run_status = phase.status
                run_error = phase.error
                if not records:
                    records = plane.incident.list_for_run(str(run_id))
                    root = plane.incident.root_for_run(str(run_id))
                steps = _failed_steps(
                    plane.workflow.list_tasks(phase.id), records, root
                )

        return RunDiagnosticsResponse(
            run_id=str(run_id),
            run_available=run_available,
            run_status=run_status,
            run_error=run_error,
            root_incident=(
                IncidentResponse.from_record(root) if root is not None else None
            ),
            failed_steps=steps,
            incident_count=len(records),
        )

    return await get_db_gate(request).run(_get, label="incidents:diagnostics")


def _utc(moment: datetime) -> datetime:
    """Aware, so a cursor and a row always compare: a naive time is UTC here."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _keyset(record: IncidentRecord) -> tuple[datetime, datetime, str]:
    """A record's place in newest-first order, as ``ORDER BY`` compares it."""
    return (_utc(record.occurred_at), _utc(record.created_at), str(record.id))


def _page_token(last: IncidentRecord) -> str:
    """The token for the page after the one that ends with ``last``."""
    return encode_cursor(
        {
            "occurred_at": last.occurred_at.isoformat(),
            "created_at": last.created_at.isoformat(),
            "id": last.id,
        }
    )


def _cursor_to_keyset(token: str) -> tuple[datetime, datetime, str]:
    """Decode a page token into the three-field keyset tuple.

    Three fields, not two: ``occurred_at`` alone is not unique — a fatal and the
    consequences it caused are frequently stamped within the same
    microsecond — and a page boundary that cannot order its rows deterministically
    duplicates or skips one.
    """
    cursor = decode_cursor(token)
    try:
        return (
            _utc(datetime.fromisoformat(str(cursor["occurred_at"]))),
            _utc(datetime.fromisoformat(str(cursor["created_at"]))),
            str(cursor["id"]),
        )
    except (KeyError, ValueError) as exc:
        raise InvalidCursorError("cursor is not an incident keyset") from exc


@project_incidents_router.get("/{project_id}/incidents", status_code=status.HTTP_200_OK)
async def list_project_incidents(
    project_id: UUID,
    request: Request,
    response: Response,
    limit: PageSize = DEFAULT_PAGE_SIZE,
    page_token: PageToken = None,
) -> PageEnvelope[IncidentResponse]:
    """Newest first, keyset-paged.

    Keyset rather than OFFSET because incidents arrive while a user is reading:
    an OFFSET page silently shifts under a new row, showing one incident twice
    and hiding another. The cursor compares the whole
    ``(occurred_at, created_at, id)`` tuple, matching ``ORDER BY`` exactly.

    Decode failures propagate as ``InvalidCursorError`` /
    ``UnsupportedCursorVersionError``, which the central handlers in
    ``ghsci.api.errors`` render as ``invalid_cursor`` /
    ``cursor_version_unsupported``.
    """
    before = _cursor_to_keyset(page_token) if page_token is not None else None

    def _list() -> PageEnvelope[IncidentResponse]:
        backend = _backend(request)
        pid = ProjectId(project_id)
        # 404 for an unknown project, matching the other project-scoped list
        # routes. Safe here: deleting a project deletes its incidents too, so
        # there is never an orphaned incident this would hide.
        backend.project_config.get_project(pid)
        # One extra row is the has-more probe — cheaper and more honest than a
        # COUNT, which would race the next insert anyway.
        records = backend.incident.list_for_project(
            str(project_id), limit=limit + 1, before=before
        )
        has_more = len(records) > limit
        page = records[:limit]
        next_token = _page_token(page[-1]) if has_more and page else None
        return PageEnvelope[IncidentResponse](
            items=[IncidentResponse.from_record(r) for r in page],
            next_page_token=next_token,
        )

    envelope = await get_db_gate(request).run(_list, label="incidents:project")
    link_next(request, response, envelope.next_page_token)
    return envelope


__all__ = [
    "FailedStep",
    "IncidentResponse",
    "RunDiagnosticsResponse",
    "incidents_router",
    "project_incidents_router",
    "run_incidents_router",
]
