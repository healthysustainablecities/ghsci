"""``/api/v1/project-deletions`` — following a project deletion (§7.2).

Its own path, not ``/api/v1/projects/{id}/deletion``, for the reason the ledger
holds no foreign key either: **the project is what is being destroyed.** A
status resource nested under the thing it outlives would 404 at exactly the
moment it became the only record of what still needs cleaning up.

The same shape as ``/api/v1/admin/user-deletions/{operation_id}``. One durable
deletion model, one way to watch it: 202 with an operation, a status resource,
and an explicit resume for a terminal failure.

Authorization is ``requested_by``, recorded when the operation was opened. It
has to be: the project's owner row is gone by the second stage, so there is
nothing left to ask.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from ghsci.api.auth_dependencies import SessionDep, request_identity
from ghsci.api.deletion_service import ProjectDeletionService
from ghsci.api.dependencies import DbGateDep
from ghsci.api.errors import ProblemError
from ghsci.storage.errors import NotFoundError
from ghsci.storage.interfaces.deletion import ProjectDeletionOperation

router = APIRouter(prefix="/api/v1/project-deletions", tags=["projects"])


class NotYourDeletionProblem(ProblemError):
    """Someone else's operation. A 404 would be the usual dodge, but the
    operation id is not guessable and the caller already knows it exists —
    saying so is more useful than pretending otherwise."""

    http_status = 403
    problem_code = "deletion_not_yours"
    problem_title = "That deletion belongs to another account"


class DeletionNotResumableProblem(ProblemError):
    http_status = 409
    problem_code = "deletion_not_resumable"
    problem_title = "That deletion cannot be resumed"


class ProjectDeletionOut(BaseModel):
    """What the caller of ``DELETE /projects/{id}`` gets, and what polling
    returns. Deliberately the same fields as ``UserDeletionOut``."""

    model_config = ConfigDict(extra="forbid")

    operation_id: str
    project_id: str
    status: str
    #: Populated once the operation stops making progress. `blocked` means a
    #: workflow is still running and it is WAITING, not failing.
    error_category: str | None = None
    detail: str | None = None
    #: There is none. A half-deleted project cannot be un-deleted, so offering
    #: a cancel would be a lie; the field exists to say so in the contract.
    cancellable: bool = False


def project_deletion_out(operation: ProjectDeletionOperation) -> ProjectDeletionOut:
    return ProjectDeletionOut(
        operation_id=operation.id,
        project_id=operation.project_id,
        status=operation.stage,
        error_category=operation.error_category,
        detail=operation.error_message,
    )


def _load(request: Request, operation_id: str) -> ProjectDeletionOperation:
    service: ProjectDeletionService | None = getattr(
        request.app.state, "deletion_service", None
    )
    if service is None:
        raise NotFoundError(f"no deletion operation {operation_id}")
    operation = service.get_operation(operation_id)
    if operation is None:
        raise NotFoundError(f"no deletion operation {operation_id}")
    identity = request_identity(request)
    if identity is None:
        # `disabled` auth mode: there are no owners, and no project route
        # enforces ownership either. Refusing here would make this the one
        # endpoint that needs an identity in a deployment that has none.
        return operation
    if identity.user.role == "admin":
        return operation
    # `requested_by` is NULL for the offline cleanup command, which runs with no
    # session at all. Those are visible to administrators only — there is no
    # owner to match against, and guessing one would be worse than saying no.
    if operation.requested_by != str(identity.user.id):
        raise NotYourDeletionProblem()
    return operation


@router.get("/{operation_id}", response_model=ProjectDeletionOut)
async def get_project_deletion(
    operation_id: str, request: Request, gate: DbGateDep, identity: SessionDep
) -> ProjectDeletionOut:
    """Follow a project deletion. Readable AFTER the project is gone — that is
    the whole reason the ledger exists."""

    return await gate.run(
        lambda: project_deletion_out(_load(request, operation_id)),
        label="project-deletions:get",
    )


@router.post("/{operation_id}/resume", response_model=ProjectDeletionOut)
async def resume_project_deletion(
    operation_id: str, request: Request, gate: DbGateDep, identity: SessionDep
) -> ProjectDeletionOut:
    """Clear a terminal failure so the reconciler picks it up again.

    Deliberately explicit: a `terminal` error stopped retrying because
    something needs a human — a permanent EACCES does not fix itself, and
    retrying it forever hides it. Replaying from the first stage is safe
    because every deletion primitive treats an absent target as success.
    """

    def _resume() -> ProjectDeletionOut:
        operation = _load(request, operation_id)
        if operation.stage == "done":
            raise DeletionNotResumableProblem("the deletion already completed")
        service = getattr(request.app.state, "deletion_service", None)
        assert service is not None  # noqa: S101 - `_load` returned, so it exists
        service.reopen(operation_id)
        reloaded = service.get_operation(operation_id)
        return project_deletion_out(reloaded or operation)

    return await gate.run(_resume, label="project-deletions:resume")
