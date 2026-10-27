"""``/api/v1/admin/access-requests`` — the queue, and turning one into an invite."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ghsci.api.auth_dependencies import AdminDep, RecentAdminDep
from ghsci.api.auth_errors import AuthUnavailableProblem
from ghsci.api.errors import ProblemError
from ghsci.api.openapi import problem_responses, rate_limited
from ghsci.api.pagination import DEFAULT_PAGE_SIZE, PageSize, PageToken, link_next
from ghsci.api.routes.admin._shared import (
    LEGACY_NEXT_CURSOR,
    AccountDeletionInProgressProblem,
    DomainNotAllowedProblem,
    LegacyCursor,
    PendingInviteProblem,
    charge_invite_mint,
    decode_cursor,
    deliver_invite,
    domain_is_allowed,
    encode_cursor,
    invite_url_for,
    no_store,
    runtime_for,
)
from ghsci.auth.audit import audit
from ghsci.auth.mail import DeliveryOutcome
from ghsci.auth.passwords import hash_token, new_token
from ghsci.auth.sessions import utcnow
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import AuthInviteId, new_row_id
from ghsci.storage.interfaces.identity import (
    AuthStoreUnavailableError,
    DuplicatePendingInviteError,
    UserDeletingError,
)

router = APIRouter()


class AccessRequestNotPendingProblem(ProblemError):
    """Two administrators worked the same row. The loser is told rather than
    silently overwriting the winner — or, worse, issuing a second invite."""

    http_status = 409
    problem_code = "access_request_not_pending"
    problem_title = "That access request has already been handled"

    def __init__(self, current_status: str) -> None:
        self.current_status = current_status
        super().__init__(f"the request is already {current_status}")

    def problem_context(self) -> dict[str, Any] | None:
        return {"status": self.current_status}


class AccessRequestOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    email: str
    note: str | None
    status: str
    created_at: datetime
    handled_at: datetime | None
    invite_id: str | None


class AccessRequestPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AccessRequestOut]
    #: Opaque continuation. Null on the last page.
    next_page_token: str | None = None
    next_cursor: str | None = Field(default=None, deprecated=LEGACY_NEXT_CURSOR)


class AccessRequestPatch(BaseModel):
    """PATCH, not DELETE. Dismissing is a decision worth keeping: it is what
    stops the same address cycling back through the queue unexplained, and it
    is what an administrator looks at when the person emails to ask."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["dismissed"]


class AccessRequestInvited(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    invite_id: str
    #: The link itself, always. What actually happened is in `delivery`:
    #: `manual` means nothing was sent and the URL is the administrator's to
    #: pass on; `relay_failed` means the invite EXISTS and delivery did not —
    #: the URL is still usable, so this is not an error.
    invite_url: str
    delivery: DeliveryOutcome
    expires_at: datetime


def _out(row: Any) -> AccessRequestOut:
    return AccessRequestOut(
        id=row.id,
        email=row.email_normalized,
        note=row.note,
        status=row.status,
        created_at=row.created_at,
        handled_at=row.handled_at,
        invite_id=None if row.invite_id is None else str(row.invite_id),
    )


@router.get("/access-requests", response_model=AccessRequestPage)
def list_access_requests(
    request: Request,
    response: Response,
    admin: AdminDep,
    status_filter: Annotated[
        Literal["pending", "invited", "dismissed"] | None, Query(alias="status")
    ] = None,
    page_token: PageToken = None,
    limit: PageSize = DEFAULT_PAGE_SIZE,
    cursor: LegacyCursor = None,
) -> AccessRequestPage:
    """The queue, oldest first. Keyset-paged on ``(created_at, id)`` — an
    offset cursor would skip or repeat rows as the queue is worked through."""

    runtime = runtime_for(request)
    after = decode_cursor(page_token or cursor)
    with runtime.store.repository() as repo:
        # One extra row answers "is there a next page" without a second query.
        rows = repo.list_access_requests(
            status=status_filter, after=after, limit=limit + 1
        )
    has_more = len(rows) > limit
    rows = rows[:limit]
    token = (
        encode_cursor(rows[-1].created_at, rows[-1].id) if has_more and rows else None
    )
    no_store(response)
    link_next(request, response, token)
    return AccessRequestPage(
        items=[_out(row) for row in rows], next_page_token=token, next_cursor=token
    )


@router.post(
    "/access-requests/{request_id}/invite",
    status_code=201,
    response_model=AccessRequestInvited,
    responses={**problem_responses(404, 409), **rate_limited(201)},
)
def convert_access_request(
    request_id: str, request: Request, response: Response, admin: RecentAdminDep
) -> AccessRequestInvited:
    """Turn a pending request into an invite, in ONE transaction.

    Both rows live in ``auth.sqlite``, so this is genuinely atomic: there is no
    state where the invite exists and the request still reads as pending, which
    would show the address twice in the queue and invite a second invite.

    The transition is a conditional UPDATE on ``status = 'pending'``, so two
    administrators acting at once resolve by row count — the loser is told,
    rather than silently creating a duplicate invite.
    """

    runtime = runtime_for(request)
    now = utcnow()
    raw = new_token()
    try:
        with runtime.store.repository() as repo, repo.transaction():
            pending = repo.get_access_request(request_id)
            if pending is None:
                raise NotFoundError(f"no access request {request_id}")
            if pending.status != "pending":
                raise AccessRequestNotPendingProblem(pending.status)
            if not domain_is_allowed(runtime, pending.email_normalized):
                raise DomainNotAllowedProblem()
            # The second minting route, so it takes the same charge. Inside the
            # transaction rather than before it because the address is not
            # known until the row is read.
            charge_invite_mint(runtime, request, pending.email_normalized)
            invite = repo.create_invite(
                invite_id=AuthInviteId(new_row_id()),
                email_normalized=pending.email_normalized,
                token_hash=hash_token(raw),
                role="member",
                purpose="invite",
                invited_by=admin.user.id,
                created_at=now,
                expires_at=now + timedelta(seconds=runtime.settings.invite_ttl_s),
            )
            if not repo.handle_access_request(
                request_id,
                status="invited",
                handled_by=admin.user.id,
                at=now,
                invite_id=invite.id,
            ):
                # Someone else won the race between the read and this update.
                raise AccessRequestNotPendingProblem("invited")
    except DuplicatePendingInviteError as exc:
        raise PendingInviteProblem() from exc
    except UserDeletingError as exc:
        raise AccountDeletionInProgressProblem() from exc
    except AuthStoreUnavailableError as exc:
        raise AuthUnavailableProblem() from exc
    audit(
        "admin.access_request.invite",
        request=request,
        actor_id=str(admin.user.id),
        target_id=request_id,
        target_email=pending.email_normalized,
    )
    invite_url = invite_url_for(request, raw)
    report = deliver_invite(
        runtime,
        request,
        pending.email_normalized,
        invite_url,
        "invite",
        invite.expires_at,
        invite_id=invite.id,
        actor_id=str(admin.user.id),
    )
    no_store(response)
    return AccessRequestInvited(
        request_id=request_id,
        invite_id=str(invite.id),
        invite_url=invite_url,
        expires_at=invite.expires_at,
        delivery=report.outcome,
    )


@router.patch("/access-requests/{request_id}", response_model=AccessRequestOut)
def update_access_request(
    request_id: str,
    body: AccessRequestPatch,
    request: Request,
    response: Response,
    admin: AdminDep,
) -> AccessRequestOut:
    """Dismiss a request. PATCH rather than DELETE: the decision is the record."""

    runtime = runtime_for(request)
    now = utcnow()
    with runtime.store.repository() as repo:
        if repo.get_access_request(request_id) is None:
            raise NotFoundError(f"no access request {request_id}")
        if not repo.handle_access_request(
            request_id, status=body.status, handled_by=admin.user.id, at=now
        ):
            raise AccessRequestNotPendingProblem("already handled")
        updated = repo.get_access_request(request_id)
    assert updated is not None  # noqa: S101 - just written in this transaction
    audit(
        "admin.access_request.dismiss",
        request=request,
        actor_id=str(admin.user.id),
        target_id=request_id,
    )
    no_store(response)
    return _out(updated)
