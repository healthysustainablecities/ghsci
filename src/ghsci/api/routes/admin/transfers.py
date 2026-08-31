"""``/api/v1/admin/projects/{id}/transfer`` — ownership transfer (§6.5).

A single endpoint over a durable resumable operation rather than a bare owner
update: transferring a project moves the uploads it references into the
destination owner's root, so the endpoint and the service that copies the files
landed together. There is exactly one transfer path.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, ConfigDict

from ghsci.api.auth_dependencies import AdminDep
from ghsci.api.dependencies import require_shared_maintenance_lease
from ghsci.api.errors import IdempotencyKeyConflictError, ProblemError
from ghsci.api.idempotency import require_idempotency_key
from ghsci.api.routes.admin._shared import (
    no_store,
    require_recent_mfa,
    runtime_for,
)
from ghsci.api.transfer_service import OwnershipTransferService, TransferRefused
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import UnknownUserError
from ghsci.storage.interfaces.project_config import UnknownProjectError

router = APIRouter()


class TransferRefusedProblem(ProblemError):
    http_status = 409
    problem_code = "transfer_refused"
    problem_title = "Ownership transfer refused"


class DestinationCodenameConflictProblem(ProblemError):
    http_status = 409
    problem_code = "destination_codename_conflict"
    problem_title = "Destination already has this project codename"
    problem_detail = (
        "Rename one of the destination owner's projects before retrying the "
        "transfer with the same idempotency key."
    )


class TransferTargetProblem(ProblemError):
    http_status = 400
    problem_code = "transfer_target_invalid"
    problem_title = "Destination user cannot receive projects"
    problem_detail = (
        "The destination must be an existing, active account — a disabled or "
        "unknown user would leave the project unreachable."
    )


class TransferRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dst_owner_id: uuid.UUID
    # The idempotency key rides the Idempotency-Key HEADER (api/idempotency.py
    # is the one convention), not a body field: a retry after a timeout sends
    # the same derived key and resumes the SAME operation.


class TransferOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: str
    project_id: str
    dst_owner_id: str
    state: str


def _require_recent_transfer_admin(request: Request, admin: AdminDep) -> None:
    """Resolve admin + recent MFA before the shared project-mutation lease.

    FastAPI evaluates decorator dependencies in order. Keeping this explicit
    avoids an unauthenticated or stale-MFA request occupying maintenance
    admission before it is refused. ``admin`` is cached and reused by the
    handler's ``AdminDep`` parameter.
    """

    require_recent_mfa(request, admin)


@router.post(
    "/projects/{project_id}/transfer",
    response_model=TransferOut,
    dependencies=[
        Depends(_require_recent_transfer_admin),
        Depends(require_shared_maintenance_lease),
    ],
)
def transfer_project(
    project_id: uuid.UUID,
    body: TransferRequest,
    request: Request,
    response: Response,
    admin: AdminDep,
    idempotency_key_header: Annotated[
        str | None, Header(alias="Idempotency-Key")
    ] = None,
) -> TransferOut:
    """Move a project and its referenced uploads to another account.

    Synchronous by design: the operation is durable and resumable, so a client
    that times out retries with the same ``Idempotency-Key`` header and picks
    up where this left off. A background job would need its own status surface
    to say the same thing.
    """

    idempotency_key = require_idempotency_key(idempotency_key_header)
    runtime = runtime_for(request)
    dst = AuthUserId(body.dst_owner_id)
    with runtime.store.repository() as repo:
        try:
            destination = repo.get_user(dst)
        except UnknownUserError as exc:
            raise TransferTargetProblem() from exc
        if destination.status != "active":
            raise TransferTargetProblem()

    deployment = request.app.state.deployment
    control = request.app.state.control_plane
    service = OwnershipTransferService(
        backend=request.app.state.backend,
        isolation=control.isolation,
        mirror=control.project_config,
        workflows=control.workflow,
        uploads_dir=deployment.storage.uploads_dir,
    )
    try:
        operation = service.transfer(
            str(project_id),
            dst_owner_id=str(dst),
            idempotency_key=idempotency_key,
        )
    except TransferRefused as exc:
        if exc.code == "project_not_found":
            # Reuse the storage error the shared handler already maps to a 404
            # problem document, so an unknown project id reads identically here
            # and on every project route.
            raise UnknownProjectError(str(project_id)) from exc
        if exc.code == "destination_codename_conflict":
            raise DestinationCodenameConflictProblem() from exc
        if exc.code == "idempotency_conflict":
            # The one API-wide conflict shape (api/idempotency.py), not a
            # transfer-specific dialect.
            raise IdempotencyKeyConflictError(exc.detail) from exc
        raise TransferRefusedProblem(exc.detail) from exc
    no_store(response)
    return TransferOut(
        operation_id=operation.id,
        project_id=operation.project_id,
        dst_owner_id=operation.dst_owner_id,
        state=operation.state,
    )
