"""``/api/v1/admin/invites`` — creating, listing and revoking invitations."""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    TypeAdapter,
    ValidationError,
)

from ghsci.api.auth_dependencies import (
    AdminDep,
    AuthRuntime,
    RecentAdminDep,
    require_auth_runtime,
)
from ghsci.api.auth_errors import RateLimitedProblem, no_store
from ghsci.api.errors import ProblemError
from ghsci.api.openapi import RATE_LIMIT_HEADERS, problem_responses, rate_limited
from ghsci.api.pagination import (
    DEFAULT_PAGE_SIZE,
    PageSize,
    PageToken,
    keyset_page,
    link_next,
)
from ghsci.api.routes.admin._shared import (
    LEGACY_NEXT_CURSOR,
    DomainNotAllowedProblem,
    InviteNotLiveProblem,
    LegacyCursor,
    charge_invite_mint,
    decode_cursor,
    encode_cursor,
    send_invite,
    translate_invite_errors,
)
from ghsci.auth.audit import audit
from ghsci.auth.emails import normalize_email
from ghsci.auth.linking import domain_allowed
from ghsci.auth.mail import DeliveryOutcome
from ghsci.auth.passwords import hash_token, new_token
from ghsci.auth.sessions import utcnow
from ghsci.settings.deployment import AuthSettings
from ghsci.storage.ids import AuthInviteId, AuthUserId, new_row_id
from ghsci.storage.interfaces.identity import (
    AuthInvite,
    DeliveryErrorCode,
    DeliveryState,
    InvitePurpose,
    UserRole,
)
from ghsci.storage.sqlite.repositories.identity import SqliteIdentityRepository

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
    runtime = require_auth_runtime(request)
    now = utcnow()

    email = normalize_email(body.email)
    if not domain_allowed(email, runtime.settings.allowed_email_domains):
        raise DomainNotAllowedProblem()
    charge_invite_mint(runtime, request, email)
    raw = new_token()
    with translate_invite_errors(), runtime.store.repository() as repo:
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
    audit(
        "admin.invite.create",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(invite.id),
        target_email=email,
        role=body.role,
        purpose=body.purpose,
    )
    # AFTER the invite has committed, and after its own audit record: rolling
    # the creation back because a mail server was down would be the wrong repair.
    invite_url, report = send_invite(
        runtime,
        request,
        raw,
        email=email,
        purpose=body.purpose,
        expires_at=invite.expires_at,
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


ApprovalOutcomeKind = Literal[
    "approved",
    "already_member",
    "already_approved",
    "conflicting_invitation",
    "domain_not_allowed",
    "invalid",
    "rate_limited",
]

#: The most addresses one request may approve: each is charged as a mint.
MAX_APPROVALS = 100

_EMAIL = TypeAdapter(EmailStr)


class ApprovalsCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Raw lines, validated one by one: a malformed line is reported, it does
    #: not fail the batch.
    emails: list[str] = Field(min_length=1, max_length=MAX_APPROVALS)
    expires_in_days: int = Field(default=30, ge=1, le=30)


class ApprovalOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: The normalised address, or the line as sent when it is not one.
    email: str
    outcome: ApprovalOutcomeKind
    #: When the approval lapses: the new invitation's, or the live one's for
    #: `already_approved`. Null otherwise.
    expires_at: datetime | None = None


class ApprovalsResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ApprovalOutcome]


class ApprovalLifetimeProblem(ProblemError):
    """400 like the schema's own 1–30 bound, so "too long" reads one way
    whichever limit it hits."""

    http_status = 400
    problem_code = "approval_lifetime_too_long"
    problem_title = "Approvals cannot last that long"
    problem_detail = (
        "expires_in_days exceeds this deployment's longest invitation lifetime."
    )


def _parse(line: str) -> tuple[str, bool]:
    """``(key, valid)``: the normalised address, or the stripped line."""
    try:
        return normalize_email(_EMAIL.validate_python(line.strip())), True
    except ValidationError:
        return line.strip(), False


@router.post(
    "/invites/approvals",
    response_model=ApprovalsResult,
    responses={**problem_responses(400), 200: {"headers": dict(RATE_LIMIT_HEADERS)}},
)
def approve_invites(
    body: ApprovalsCreate, request: Request, response: Response, admin: RecentAdminDep
) -> ApprovalsResult:
    """Approve a list of addresses: one member invitation each, no mail (§4.5).

    The colleague signs in with Google or GitHub under the address and the
    callback redeems the invitation by verified email; the raw token is
    discarded, and Resend mints a link for anyone who needs one. A live
    invitation is never touched — extending a member one would need a rotation
    that kills a link already sent, and an admin or recovery one must not be
    downgraded. One outcome per distinct address, in the order sent.
    """

    runtime = require_auth_runtime(request)
    settings = runtime.settings
    lifetime = timedelta(days=body.expires_in_days)
    if lifetime.total_seconds() > settings.invite_max_lifetime_s:
        raise ApprovalLifetimeProblem()

    now = utcnow()
    entries = list(dict.fromkeys(_parse(line) for line in body.emails))
    items: list[ApprovalOutcome] = []
    with translate_invite_errors(), runtime.store.repository() as repo:
        for index, (email, valid) in enumerate(entries):
            if not valid:
                items.append(ApprovalOutcome(email=email, outcome="invalid"))
                continue
            if not domain_allowed(email, settings.allowed_email_domains):
                items.append(ApprovalOutcome(email=email, outcome="domain_not_allowed"))
                continue
            try:
                with repo.transaction():
                    items.append(
                        _approve_one(
                            repo, runtime, request, admin.user.id, email, now, lifetime
                        )
                    )
            except RateLimitedProblem:
                # The budget is spent: what is done stays done, the rest waits.
                items += [
                    ApprovalOutcome(email=rest, outcome="rate_limited")
                    for rest, _ in entries[index:]
                ]
                break
    audit(
        "admin.invite.approve_bulk",
        request=request,
        actor_id=str(admin.user.id),
        outcomes=dict(Counter(item.outcome for item in items)),
    )
    no_store(response)
    return ApprovalsResult(items=items)


def _approve_one(
    repo: SqliteIdentityRepository,
    runtime: AuthRuntime,
    request: Request,
    admin_id: AuthUserId,
    email: str,
    now: datetime,
    lifetime: timedelta,
) -> ApprovalOutcome:
    """One address, inside the caller's transaction."""

    if repo.get_user_by_email(email) is not None:
        return ApprovalOutcome(email=email, outcome="already_member")
    live = next(
        (
            i
            for i in repo.list_invites_for_email(email)
            if i.accepted_at is None and i.revoked_at is None and i.expires_at > now
        ),
        None,
    )
    if live is not None:
        if live.role == "member" and live.purpose == "invite":
            return ApprovalOutcome(
                email=email, outcome="already_approved", expires_at=live.expires_at
            )
        return ApprovalOutcome(email=email, outcome="conflicting_invitation")
    charge_invite_mint(runtime, request, email)
    # An expired pending row is revoked and replaced by `create_invite` itself,
    # in this transaction (§4.5 revoke-and-replace).
    invite = repo.create_invite(
        invite_id=AuthInviteId(new_row_id()),
        email_normalized=email,
        token_hash=hash_token(new_token()),
        role="member",
        purpose="invite",
        invited_by=admin_id,
        created_at=now,
        expires_at=now + lifetime,
    )
    for pending in repo.list_access_requests_for_email(email):
        if pending.status == "pending":
            repo.handle_access_request(
                pending.id,
                status="invited",
                handled_by=admin_id,
                at=now,
                invite_id=invite.id,
            )
    audit(
        "admin.invite.create",
        request=request,
        actor_id=str(admin_id),
        target_id=str(invite.id),
        target_email=email,
        role="member",
        purpose="invite",
        via="approval",
    )
    return ApprovalOutcome(
        email=email, outcome="approved", expires_at=invite.expires_at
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

    runtime = require_auth_runtime(request)
    after = decode_cursor(page_token or cursor)
    with runtime.store.repository() as repo:
        # One extra row answers "is there a next page" without a second query.
        invites, token = keyset_page(
            repo.list_invites(after=after, limit=limit + 1),
            limit,
            token_of=lambda last: encode_cursor(last.created_at, str(last.id)),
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

    runtime = require_auth_runtime(request)
    now = utcnow()
    invite_key = AuthInviteId(invite_id)
    with translate_invite_errors(), runtime.store.repository() as repo:
        # The admission read, in its OWN transaction. `rotation_count` from
        # here is the compare-and-swap value: read inside the rotation's
        # transaction it would be tautological, because `BEGIN IMMEDIATE`
        # means nothing can commit in between.
        current = repo.get_invite(invite_key)

    expires_at = _extended_expiry(current, now, runtime.settings)
    # Before the mutation, so a later 409 still costs a token.
    charge_invite_mint(runtime, request, current.email_normalized)
    raw = new_token()
    with translate_invite_errors(), runtime.store.repository() as repo:
        repo.rotate_invite_token(
            invite_key,
            token_hash=hash_token(raw),
            expires_at=expires_at,
            at=now,
            expected_rotation_count=current.rotation_count,
        )
    audit(
        "admin.invite.resend",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(invite_id),
        target_email=current.email_normalized,
        purpose=current.purpose,
    )
    invite_url, report = send_invite(
        runtime,
        request,
        raw,
        email=current.email_normalized,
        purpose=current.purpose,
        expires_at=expires_at,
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


@router.delete("/invites/{invite_id}", status_code=204, response_class=Response)
def revoke_invite(
    invite_id: uuid.UUID, request: Request, response: Response, admin: AdminDep
) -> None:
    """No ``require_recent_admin``, deliberately, and the asymmetry is a decision.

    Revoking only REMOVES access. A walked-away session can lock people out
    with it, which is recoverable; it cannot let anybody in. Resend mints a
    live credential, so that one is gated.
    """

    runtime = require_auth_runtime(request)
    with translate_invite_errors(), runtime.store.repository() as repo:
        repo.revoke_invite(AuthInviteId(invite_id), utcnow())
    audit(
        "admin.invite.revoke",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(invite_id),
    )
    no_store(response)
