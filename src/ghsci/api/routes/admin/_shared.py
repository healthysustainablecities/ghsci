"""Problems, guards and cursors shared by the ``/api/v1/admin`` modules.

Split out rather than duplicated: an administrator hitting two different admin
routes must get the same 409 for the same reason. (The §4.9 recent-MFA gate
itself lives in ``auth_dependencies.require_recent_admin`` — a named
dependency the route-policy structural test can prove attached.)
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Annotated, Any, ClassVar, Literal

from fastapi import Query, Request

from ghsci.api.auth_dependencies import AuthRuntime
from ghsci.api.auth_errors import AuthUnavailableProblem, translate_auth_errors
from ghsci.api.errors import ProblemError
from ghsci.api.middleware.ratelimit import charge
from ghsci.api.pagination import InvalidCursorError
from ghsci.api.pagination import decode_cursor as _decode_versioned_cursor
from ghsci.api.pagination import encode_cursor as _encode_versioned_cursor
from ghsci.auth.audit import audit
from ghsci.auth.linking import domain_allowed
from ghsci.auth.mail import DeliveryReport, Invitation, InvitationDelivery
from ghsci.auth.sessions import utcnow
from ghsci.storage.ids import AuthInviteId
from ghsci.storage.interfaces.identity import (
    AuthStoreUnavailableError,
    DuplicatePendingInviteError,
    InviteNotLiveError,
    InviteNotLiveReason,
    LastActiveAdminError,
    UnknownInviteError,
    UnknownUserError,
    UserDeletingError,
)

_log = logging.getLogger("ghsci.auth")

#: The admin lists' old name for ``page_token``, accepted for one release so a
#: console loaded before the upgrade keeps paging. The contract marks it
#: deprecated; ``page_token`` wins when both are sent.
LegacyCursor = Annotated[
    str | None,
    Query(
        deprecated=True,
        description="Deprecated: the old name of `page_token`, accepted for one "
        "release.",
    ),
]

#: Its answering half, on the page models: the same token as ``next_page_token``.
LEGACY_NEXT_CURSOR = "Use next_page_token; next_cursor goes in the next release."


# --- problems --------------------------------------------------------


class PendingInviteProblem(ProblemError):
    http_status = 409
    problem_code = "invite_pending"
    problem_title = "A pending invite already exists for this address"


class DomainNotAllowedProblem(ProblemError):
    http_status = 400
    problem_code = "domain_not_allowed"
    problem_title = "Email domain is not permitted"


class LastAdminProblem(ProblemError):
    http_status = 409
    problem_code = "last_active_admin"
    problem_title = "Cannot remove the last active administrator"


class AccountDeletionInProgressProblem(ProblemError):
    http_status = 409
    problem_code = "account_deletion_in_progress"
    problem_title = "Account deletion is in progress"
    problem_detail = (
        "This account is permanently frozen until its existing deletion "
        "operation completes or is resumed by an administrator."
    )


class UserNotFoundProblem(ProblemError):
    http_status = 404
    problem_code = "user_not_found"
    problem_title = "User not found"


class InviteNotFoundProblem(ProblemError):
    http_status = 404
    problem_code = "invite_not_found"
    problem_title = "Invite not found"


#: The route's vocabulary, COMPOSED on the repository's rather than restated.
#: The extra value is a policy decision the repository does not make — it takes
#: `expires_at` as given and has no settings — but two independently written
#: Literals would drift silently, since `problem_context()` returns
#: `dict[str, Any]` and mypy would say nothing if the storage one grew a member.
InviteNotLiveState = InviteNotLiveReason | Literal["expired_beyond_extension"]


class InviteNotLiveProblem(ProblemError):
    """The invitation exists but cannot be resent, and the reason matters.

    Unlike every sibling here, this one carries per-instance data. Two things
    depend on it, and BOTH are required:

    * the sentence, which is why ``problem_detail`` is ``None`` — the error
      renderer then falls back to ``str(exc)`` and the message reaches
      ``problemMessage``'s `detail` branch with no frontend change. A static
      detail would collapse all four states into one sentence and the closed
      set would buy nothing;
    * ``context.state``, which the console branches on — the
      ``expired_beyond_extension`` case swaps Resend for Invite again, and the
      client cannot derive that: the lifetime settings are not exposed by any
      endpoint, so ``created_at`` alone is not enough.
    """

    http_status = 409
    problem_code = "invite_not_live"
    problem_title = "That invitation can no longer be resent"
    problem_detail = None

    _MESSAGES: ClassVar[dict[str, str]] = {
        "accepted": "That invitation has already been accepted.",
        "revoked": "That invitation was revoked. Invite the address again.",
        "superseded": (
            "Someone else resent that invitation a moment ago. Reload to see "
            "the current one."
        ),
        "expired_beyond_extension": (
            "That invitation is too old to extend. Invite the address again."
        ),
    }

    def __init__(self, state: InviteNotLiveState) -> None:
        self.state = state
        super().__init__(self._MESSAGES[state])

    def problem_context(self) -> dict[str, Any] | None:
        return {"state": self.state}


# --- guards ----------------------------------------------------------


def _invite_url(runtime: AuthRuntime, raw_token: str) -> str:
    base = runtime.settings.public_base_url
    prefix = str(base).rstrip("/") if base is not None else ""
    return f"{prefix}/invite#token={raw_token}"


def domain_is_allowed(runtime: AuthRuntime, email_normalized: str) -> bool:
    """The §4.7 rule, applied to an invite. Shared with OAuth sign-in so the
    two doors into this deployment cannot disagree about who may come in."""

    return domain_allowed(email_normalized, runtime.settings.allowed_email_domains)


# --- invites -------------------------------------------------------


@contextmanager
def translate_invite_errors() -> Iterator[None]:
    """The identity store's invite failures, as the problems the invite routes
    answer: a pending invite for the address (409), an account being deleted
    (409), an unknown or no-longer-live invite (404 / 409), the store down (503).
    """
    try:
        yield
    except DuplicatePendingInviteError as exc:
        raise PendingInviteProblem() from exc
    except UserDeletingError as exc:
        raise AccountDeletionInProgressProblem() from exc
    except UnknownInviteError as exc:
        raise InviteNotFoundProblem() from exc
    except InviteNotLiveError as exc:
        raise InviteNotLiveProblem(exc.state) from exc
    except AuthStoreUnavailableError as exc:
        raise AuthUnavailableProblem() from exc


@contextmanager
def translate_user_errors() -> Iterator[None]:
    """The identity store's account failures, as the problems the user routes
    answer: an unknown account (404), the last active administrator (409), an
    account being deleted (409)."""
    try:
        yield
    except UnknownUserError as exc:
        raise UserNotFoundProblem() from exc
    except LastActiveAdminError as exc:
        raise LastAdminProblem() from exc
    except UserDeletingError as exc:
        raise AccountDeletionInProgressProblem() from exc


def fresh_invite_expiry(runtime: AuthRuntime, now: datetime) -> datetime:
    """When a newly minted invite stops working: the configured TTL from now."""
    return now + timedelta(seconds=runtime.settings.invite_ttl_s)


def keyset_page[Row](rows: list[Row], limit: int) -> tuple[list[Row], str | None]:
    """One admin page from ``limit + 1`` rows read in keyset order: the page, and
    the cursor after its last row when the extra row says there is more. Rows
    carry ``created_at`` and ``id`` (:func:`encode_cursor`)."""
    page = rows[:limit]
    if len(rows) <= limit or not page:
        return page, None
    last: Any = page[-1]
    return page, encode_cursor(last.created_at, str(last.id))


# --- cursors ---------------------------------------------------------


def encode_cursor(created_at: datetime, row_id: str) -> str:
    """One opaque ``(created_at, id)`` cursor for every admin list.

    The id is in the cursor because two rows can share a timestamp, and a
    cursor that ignored the tie would drop or repeat one of them.

    Encoded via the shared versioned codec (``api.pagination``) rather than a
    second bare-base64 dialect: version-prefixed tokens are what let an
    encoding rotation 400 stale cursors into a clean first-page reset instead
    of silently misreading them — the property the shared codec exists for,
    which the old unversioned admin cursors forfeited.
    """

    return _encode_versioned_cursor({"v": created_at.isoformat(), "id": str(row_id)})


def decode_cursor(cursor: str | None) -> tuple[datetime, str] | None:
    if not cursor:
        return None
    # Invalid / wrong-version tokens raise the shared pagination errors and
    # surface through the app-level handlers (400 invalid_cursor /
    # cursor_version_unsupported), same as every other paginated surface.
    payload = _decode_versioned_cursor(cursor)
    try:
        return datetime.fromisoformat(str(payload["v"])), str(payload["id"])
    except (KeyError, ValueError) as exc:
        raise InvalidCursorError("that cursor is not readable") from exc


def charge_invite_mint(
    runtime: AuthRuntime, request: Request, email_normalized: str
) -> None:
    """Charged by all three minting routes, keyed on the ADDRESS.

    Keyed on the address rather than the actor so a revoke/create/resend loop
    cannot reset it. Charged BEFORE the mutation, so a request that then 409s
    still consumes a token — fail-closed, and it stops probing.

    ``translate_auth_errors`` is not optional here: no app-level handler maps
    ``RateLimitedError``, so raised bare it escapes as an unhandled **500**
    rather than the 429 with ``Retry-After`` that ``RateLimitedProblem`` emits.

    Three residuals, all admin-only and low severity at that trust level:
    ``normalize_email`` trims and lowercases and nothing more, so ``+tag``
    variants are distinct keys hitting one mailbox; LRU eviction at 10k keys
    can drop a key that is currently over its limit; and the pre-mutation
    charge above.
    """

    with translate_auth_errors():
        charge(
            request,
            utcnow(),
            policy="invite-mint",
            limiter=runtime.limiter_invite_mint,
            key=email_normalized,
            global_limiter=runtime.limiter_invite_mint_global,
        )


# --- delivery --------------------------------------------------------


def send_invite(
    runtime: AuthRuntime,
    request: Request,
    raw_token: str,
    *,
    email: str,
    purpose: str,
    expires_at: datetime,
    invite_id: AuthInviteId,
    actor_id: str,
    resend: bool = False,
) -> tuple[str, DeliveryReport]:
    """The invite link for ``raw_token``, and the report of delivering it.

    Called AFTER the invite has committed and been audited: delivery is a
    separate act with a separate outcome, and an invite that exists but was not
    delivered is a normal, recoverable state. The link is returned beside the
    report because the administrator's response is where it must always be.
    """
    invite_url = _invite_url(runtime, raw_token)
    report = deliver_invite(
        runtime,
        request,
        email,
        invite_url,
        purpose,
        expires_at,
        invite_id=invite_id,
        actor_id=actor_id,
        resend=resend,
    )
    return invite_url, report


def deliver_invite(
    runtime: AuthRuntime,
    request: Request,
    email: str,
    invite_url: str,
    purpose: str,
    expires_at: datetime,
    *,
    invite_id: AuthInviteId,
    actor_id: str | None = None,
    resend: bool = False,
) -> DeliveryReport:
    """The ONE place an invite is handed to delivery.

    No thread and no queue. A sync FastAPI handler already runs in the worker
    threadpool, so a bounded SMTP call blocks that worker and nothing else;
    spawning a thread per email would add an unbounded pool to save nothing.

    The URL is passed in rather than rebuilt, so the address that was delivered
    and the one returned to the administrator cannot diverge. Neither the URL
    nor the rendered message is ever logged — the audit record says delivery
    was attempted, to whom, and what happened.

    The outcome is persisted in two short writes bracketing the send, each
    opening its **own** repository block. Not one block around everything:
    ``repository()`` checks out of a bounded pool with a timeout, and holding a
    pooled connection across a blocking SMTP call would pin it for the whole
    delivery budget. The split is also what makes ``unknown`` mean something —
    see ``begin_invite_delivery``.

    Neither write may fail the caller. This runs *after* the invite has
    committed, outside any transaction, so letting a pool timeout escape would
    turn a successfully created invitation into a 500 — the exact failure
    ``InvitationDelivery.deliver`` refuses to produce one layer up.
    """

    rotation_count = _begin_delivery(runtime, invite_id)
    delivery: InvitationDelivery = runtime.invitations
    report = delivery.deliver(
        Invitation(
            email=email,
            invite_url=invite_url,
            purpose=purpose,
            expires_at=expires_at,
            resend=resend,
        )
    )
    if rotation_count is not None:
        # Skipped, never written unconditionally, when the opening write did
        # not land: an unguarded stamp would clobber a live newer attempt and
        # reintroduce the race the compare-and-swap exists to prevent.
        _record_delivery(runtime, invite_id, report, rotation_count)
    # Recorded for EVERY outcome, `manual` included. The default deployment
    # sends nothing, and an audit trail that goes silent exactly when no mail
    # was sent cannot answer "was this person ever actually contacted?".
    #
    # `audit`'s own vocabulary is success/failure/denied; the delivery's is
    # manual/relay_sent/relay_failed. Mapped rather than overloaded, so an
    # alerting rule matching `outcome="failure"` catches an undelivered
    # invitation alongside every other failure, and `delivery` keeps the
    # specific word for a human reading the record. `manual` maps to success:
    # the system did exactly what it was configured to do.
    audit(
        "admin.invite.deliver",
        request=request,
        outcome="failure" if report.outcome == "relay_failed" else "success",
        actor_id=actor_id,
        target_email=email,
        delivery=report.outcome,
        # On the existing `reason` key rather than a new one: `_ALLOWED_FIELDS`
        # is what stops anything unexpected reaching the archive, and every
        # field added to it is a field that has to stay closed forever.
        reason=report.error,
    )
    return report


def _begin_delivery(runtime: AuthRuntime, invite_id: AuthInviteId) -> int | None:
    try:
        with runtime.store.repository() as repo:
            return repo.begin_invite_delivery(invite_id, at=utcnow())
    except AuthStoreUnavailableError:
        # The mail still goes; only the bookkeeping is lost, and the row then
        # reads "Not sent yet" for a message that was sent. Non-fatal by
        # design — see the docstring.
        _log.warning("could not open the auth store to record a delivery attempt")
        return None


def _record_delivery(
    runtime: AuthRuntime,
    invite_id: AuthInviteId,
    report: DeliveryReport,
    rotation_count: int,
) -> None:
    try:
        with runtime.store.repository() as repo:
            repo.record_invite_delivery(
                invite_id,
                state=report.outcome,
                error=report.error,
                expected_rotation_count=rotation_count,
            )
    except AuthStoreUnavailableError:
        _log.warning("could not open the auth store to record a delivery outcome")
