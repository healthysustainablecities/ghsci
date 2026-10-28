"""Shared HTTP orchestration for administrator and self-service account deletion.

Caller-specific authorization and audit events remain in the routes; the durable
service in account_deletion stays independent of FastAPI.
"""

from typing import Any

from fastapi import Request
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from ghsci.api.auth_errors import AuthUnavailableProblem
from ghsci.api.dependencies import get_control_plane
from ghsci.api.errors import ProblemError
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import (
    LastActiveAdminError,
    UserDeletionOperation,
)


class LastAdminProblem(ProblemError):
    http_status = 409
    problem_code = "last_active_admin"
    problem_title = "Cannot remove the last active administrator"


class ConfirmationMismatchProblem(ProblemError):
    http_status = 400
    problem_code = "confirmation_mismatch"
    problem_title = "The confirmation address does not match that account"


class TransferInFlightProblem(ProblemError):
    http_status = 409
    problem_code = "transfer_in_flight"
    problem_title = "An ownership transfer involving this account is in flight"

    def __init__(self, operation_id: str) -> None:
        self.operation_id = operation_id
        super().__init__(f"transfer {operation_id} is still in flight")

    def problem_context(self) -> dict[str, Any] | None:
        return {"operation_id": self.operation_id}


class UserDeletionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: str
    status: str
    error_category: str | None = None
    detail: str | None = None
    projects_total: int = 0
    projects_deleted: int = 0
    cancellable: bool = False


def deletion_out(runtime: Any, operation: Any) -> UserDeletionOut:
    with runtime.store.repository() as repo:
        captured = repo.captured_projects(operation.id)
    return UserDeletionOut(
        operation_id=operation.id,
        status=operation.stage,
        error_category=operation.error_category,
        detail=operation.error_message,
        projects_total=len(captured),
        projects_deleted=sum(1 for entry in captured if entry.state == "deleted"),
    )


def _assert_no_inflight_transfer(request: Request, user_id: str) -> None:
    plane = get_control_plane(request)
    if plane is not None:
        active = plane.isolation.active_transfer_for_owner(user_id)
        if active is not None:
            raise TransferInFlightProblem(active.id)


async def freeze_account(
    request: Request, target: Any, *, actor_id: AuthUserId
) -> UserDeletionOperation:
    service = getattr(request.app.state, "account_deletion_service", None)
    if service is None:
        raise AuthUnavailableProblem()
    try:
        async with request.app.state.maintenance.exclusive():
            # The check and the freeze share the lease so a transfer cannot
            # start between them. Both directions are checked by the ledger.
            await run_in_threadpool(
                _assert_no_inflight_transfer, request, str(target.id)
            )
            operation: UserDeletionOperation = await run_in_threadpool(
                service.freeze,
                target.id,
                email_hint=target.email_normalized,
                actor_id=actor_id,
            )
    except LastActiveAdminError as exc:
        raise LastAdminProblem() from exc
    return operation
