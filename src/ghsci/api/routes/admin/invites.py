"""``/api/v1/admin/invites`` — creating, listing and revoking invitations."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr, Field

from ghsci.api.auth_dependencies import AdminDep, RecentAdminDep
from ghsci.api.auth_errors import AuthUnavailableProblem
from ghsci.api.openapi import problem_responses, rate_limited
from ghsci.api.pagination import DEFAULT_PAGE_SIZE, PageSize, PageToken, link_next
from ghsci.api.routes.admin._shared import (
    LEGACY_NEXT_CURSOR,
    AccountDeletionInProgressProblem,
    DomainNotAllowedProblem,
    InviteNotFoundProblem,
    InviteNotLiveProblem,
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
from ghsci.auth.emails import normalize_email
from ghsci.auth.mail import DeliveryOutcome
from ghsci.auth.passwords import hash_token, new_token
from ghsci.auth.sessions import utcnow
from ghsci.settings.deployment import AuthSettings
from ghsci.storage.ids import AuthInviteId, new_row_id
from ghsci.storage.interfaces.identity import (
    AuthInvite,
    AuthStoreUnavailableError,
    DeliveryErrorCode,
    DeliveryState,
    DuplicatePendingInviteError,
    InviteNotLiveError,
    InvitePurpose,
    UnknownInviteError,
    UserDeletingError,
    UserRole,
)

router = APIRouter()


class InviteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    role: UserRole = "member"
    purpose: InvitePurpose = "invite"


class InviteOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    email: str
    role: str
    purpose: str
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None
    revoked_at: datetime | None

    #: What happened to the mail for the CURRENT token. `rotated_at` and
    #: `rotation_count` stay server-side — load-bearing internally (the OAuth
    #: binding and the compare-and-swap), but nothing renders them.
    delivery_state: DeliveryState
    #: NULL means nothing has been attempted for this token: freshly created,
    #: freshly resent, or predating the delivery columns. It is what separates
    #: "not sent yet" from "outcome unrecorded" — both of which read `unknown`.
    delivery_last_attempt_at: datetime | None
    delivery_error: DeliveryErrorCode | None


class InvitePage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[InviteOut]
    #: Opaque continuation. Null on the last page.
    next_page_token: str | None = None
    next_cursor: str | None = Field(default=None, deprecated=LEGACY_NEXT_CURSOR)


class InviteIssued(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    #: ALWAYS returned, whatever delivery did. The invite exists either way,
    #: and withholding the URL after a failed send would leave the
    #: administrator with an invite they cannot pass on.
    invite_url: str
    #: `manual` — nothing was sent, hand it over yourself. `relay_sent` — a
    #: relay accepted it, which is the strongest claim available and is NOT
    #: delivery. `relay_failed` — the invite EXISTS and delivery did not; use
    #: the URL.
    delivery: DeliveryOutcome
    expires_at: datetime


def _out(invite: AuthInvite) -> InviteOut:
    return InviteOut(
        id=invite.id,
        email=invite.email_normalized,
        role=invite.role,
        purpose=invite.purpose,
        created_at=invite.created_at,
        expires_at=invite.expires_at,
        accepted_at=invite.accepted_at,
        revoked_at=invite.revoked_at,
        delivery_state=invite.delivery_state,
        delivery_last_attempt_at=invite.delivery_last_attempt_at,
        delivery_error=invite.delivery_error,
    )


@router.post(
    "/invites",
    status_code=201,
    response_model=InviteIssued,
    responses={**problem_responses(409), **rate_limited(201)},
)
def create_invite(
    body: InviteCreate, request: Request, response: Response, admin: RecentAdminDep
) -> InviteIssued:
    runtime = runtime_for(request)
    now = utcnow()

    email = normalize_email(body.email)
    if not domain_is_allowed(runtime, email):
        raise DomainNotAllowedProblem()
    charge_invite_mint(runtime, request, email)
    raw = new_token()
    try:
        with runtime.store.repository() as repo:
            invite = repo.create_invite(
                invite_id=AuthInviteId(new_row_id()),
                email_normalized=email,
                token_hash=hash_token(raw),
                role=body.role,
                purpose=body.purpose,
                invited_by=admin.user.id,
                created_at=now,
                expires_at=now + timedelta(seconds=runtime.settings.invite_ttl_s),
            )
    except DuplicatePendingInviteError as exc:
        raise PendingInviteProblem() from exc
    except UserDeletingError as exc:
        raise AccountDeletionInProgressProblem() from exc
    except AuthStoreUnavailableError as exc:
        raise AuthUnavailableProblem() from exc
    audit(
        "admin.invite.create",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(invite.id),
        target_email=email,
        role=body.role,
        purpose=body.purpose,
    )
    # AFTER the invite has committed, and after its own audit record. Delivery
    # is a separate act with a separate outcome: an invite that exists but was
    # not delivered is a normal, recoverable state, and rolling the creation
    # back because a mail server was down would be the wrong repair.
    invite_url = invite_url_for(request, raw)
    report = deliver_invite(
        runtime,
        request,
        email,
        invite_url,
        body.purpose,
        invite.expires_at,
        invite_id=invite.id,
        actor_id=str(admin.user.id),
    )
    no_store(response)
    return InviteIssued(
        id=invite.id,
        invite_url=invite_url,
        expires_at=invite.expires_at,
        delivery=report.outcome,
    )


@router.get("/invites", response_model=InvitePage)
def list_invites(
    request: Request,
    response: Response,
    admin: AdminDep,
    page_token: PageToken = None,
    limit: PageSize = DEFAULT_PAGE_SIZE,
    cursor: LegacyCursor = None,
) -> InvitePage:
    """Newest first, keyset-paged on ``(created_at, id)``.

    Paged for the same reason the access-request queue is, only more so:
    reissuing is revoke-and-create, so one address accumulates a row per
    attempt and this table outgrows the user table it describes.
    """

    runtime = runtime_for(request)
    after = decode_cursor(page_token or cursor)
    with runtime.store.repository() as repo:
        # One extra row answers "is there a next page" without a second query.
        invites = repo.list_invites(after=after, limit=limit + 1)
    has_more = len(invites) > limit
    invites = invites[:limit]
    token = (
        encode_cursor(invites[-1].created_at, str(invites[-1].id))
        if has_more and invites
        else None
    )
    no_store(response)
    link_next(request, response, token)
    return InvitePage(
        items=[_out(invite) for invite in invites],
        next_page_token=token,
        next_cursor=token,
    )


@router.post(
    "/invites/{invite_id}/resend",
    response_model=InviteIssued,
    responses={**problem_responses(404, 409), **rate_limited()},
)
def resend_invite(
    invite_id: uuid.UUID, request: Request, response: Response, admin: RecentAdminDep
) -> InviteIssued:
    """Mint a fresh link on the SAME invitation and send it again.

    Not revoke-and-create, which is what the console used to do client-side:
    that minted a new row, silently rewrote ``purpose`` to ``invite``, and on
    half-failure left the address with no working invitation at all. Rotating
    in place keeps the row identity ``auth_access_request.invite_id`` points
    at and the ``created_at`` the keyset cursor depends on. It is also what
    Okta (``/lifecycle/reactivate``) and Cognito (``MessageAction=RESEND``) do.

    ``invite_url`` is always returned, and a failed delivery is still a 200:
    the previous link is already dead, so this response is the only place the
    working credential exists.

    Declared ``def``, like every sibling — Starlette runs sync handlers in the
    worker threadpool, and an ``async def`` would put the retry pause and the
    blocking SMTP call on the event loop.
    """

    runtime = runtime_for(request)
    now = utcnow()
    invite_key = AuthInviteId(invite_id)
    try:
        with runtime.store.repository() as repo:
            # The admission read, in its OWN transaction. `rotation_count` from
            # here is the compare-and-swap value: read inside the rotation's
            # transaction it would be tautological, because `BEGIN IMMEDIATE`
            # means nothing can commit in between.
            current = repo.get_invite(invite_key)
    except UnknownInviteError as exc:
        raise InviteNotFoundProblem() from exc
    except AuthStoreUnavailableError as exc:
        raise AuthUnavailableProblem() from exc

    expires_at = _extended_expiry(current, now, runtime.settings)
    # Before the mutation, so a later 409 still costs a token.
    charge_invite_mint(runtime, request, current.email_normalized)
    raw = new_token()
    try:
        with runtime.store.repository() as repo:
            repo.rotate_invite_token(
                invite_key,
                token_hash=hash_token(raw),
                expires_at=expires_at,
                at=now,
                expected_rotation_count=current.rotation_count,
            )
    except UnknownInviteError as exc:
        raise InviteNotFoundProblem() from exc
    except InviteNotLiveError as exc:
        raise InviteNotLiveProblem(exc.state) from exc
    except AuthStoreUnavailableError as exc:
        raise AuthUnavailableProblem() from exc
    audit(
        "admin.invite.resend",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(invite_id),
        target_email=current.email_normalized,
        purpose=current.purpose,
    )
    invite_url = invite_url_for(request, raw)
    report = deliver_invite(
        runtime,
        request,
        current.email_normalized,
        invite_url,
        current.purpose,
        expires_at,
        invite_id=invite_key,
        actor_id=str(admin.user.id),
        # The mail says so. The recipient may hold two messages that look
        # alike, and the dead link's page cannot tell them apart — `/probe`
        # answers one shape for expired, revoked and unknown.
        resend=True,
    )
    no_store(response)
    return InviteIssued(
        id=invite_key,
        invite_url=invite_url,
        expires_at=expires_at,
        delivery=report.outcome,
    )


def _extended_expiry(
    invite: AuthInvite, now: datetime, settings: AuthSettings
) -> datetime:
    """How far a resend may push the expiry — a ROUTE decision.

    The repository takes ``expires_at`` as given: it holds a bare connection
    and has no settings. Safe here because ``created_at`` is immutable, so
    there is no time-of-check/time-of-use gap.

    Without a cap, five resends an hour against a 7-day TTL keeps an invitation
    alive forever and the sweep never collects it. Past it the answer is a 409
    rather than a longer extension — a month-old unanswered invitation should
    be re-decided, not extended.

    The predicate is on REMAINING lifetime, never on ``now + ttl``:
    ``if now + ttl > cap`` would fire on any invite older than
    ``max_lifetime - ttl`` — 23 days at the defaults — so clamping would never
    happen and resend would 409 three weeks early. The floor subsumes the
    already-past-the-cap case and also stops the clamp handing back a link with
    seconds to live *after* rotation has destroyed the previous one.
    """

    cap = invite.created_at + timedelta(seconds=settings.invite_max_lifetime_s)
    if (cap - now).total_seconds() < settings.invite_min_resend_lifetime_s:
        raise InviteNotLiveProblem("expired_beyond_extension")
    return min(now + timedelta(seconds=settings.invite_ttl_s), cap)


@router.delete("/invites/{invite_id}", status_code=204)
def revoke_invite(
    invite_id: uuid.UUID, request: Request, response: Response, admin: AdminDep
) -> Response:
    """No ``require_recent_admin``, deliberately, and the asymmetry is a decision.

    Revoking only REMOVES access. A walked-away session can lock people out
    with it, which is recoverable; it cannot let anybody in. Resend mints a
    live credential, so that one is gated.
    """

    runtime = runtime_for(request)
    try:
        with runtime.store.repository() as repo:
            repo.revoke_invite(AuthInviteId(invite_id), utcnow())
    except UnknownInviteError as exc:
        raise InviteNotFoundProblem() from exc
    audit(
        "admin.invite.revoke",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(invite_id),
    )
    no_store(response)
    response.status_code = 204
    return response
