"""Problems, guards and cursors shared by the ``/api/v1/admin`` modules.

Split out rather than duplicated: an administrator hitting two different admin
routes must get the same 409 for the same reason, and two copies of
``_require_recent_mfa`` is how one of them quietly stops requiring it.
"""

from __future__ import annotations

import base64
import json
import logging
from datetime import datetime

from fastapi import Request, Response

from ghsci.api.auth_dependencies import AuthRuntime, Identity, get_auth_runtime
from ghsci.api.auth_errors import (
    NO_STORE,
    AuthUnavailableProblem,
    RecentMfaRequiredProblem,
)
from ghsci.api.errors import ProblemError
from ghsci.api.pagination import InvalidCursorError
from ghsci.auth.audit import audit
from ghsci.auth.linking import domain_allowed
from ghsci.auth.mail import DeliveryReport, Invitation, InvitationDelivery
from ghsci.auth.sessions import utcnow
from ghsci.storage.ids import AuthInviteId
from ghsci.storage.interfaces.identity import AuthStoreUnavailableError

_log = logging.getLogger("ghsci.auth")

#: Page size ceiling for every admin list. A cursor endpoint with no cap is a
#: way to ask the server to serialize the whole table in one response.
MAX_ADMIN_PAGE = 200
DEFAULT_ADMIN_PAGE = 50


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


# --- guards ----------------------------------------------------------


def runtime_for(request: Request) -> AuthRuntime:
    runtime = get_auth_runtime(request)
    if runtime is None:  # pragma: no cover - admin router only mounts with auth
        raise AuthUnavailableProblem()
    return runtime


def require_recent_mfa(request: Request, admin: Identity) -> None:
    """§4.9. A walk-away session must not be usable to take the application
    over, so role/status changes, deletion and recovery invites all re-verify."""

    runtime = runtime_for(request)
    if not runtime.sessions.has_recent_mfa(admin.session, now=utcnow()):
        raise RecentMfaRequiredProblem()


def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = NO_STORE


def invite_url_for(request: Request, raw_token: str) -> str:
    runtime = runtime_for(request)
    base = runtime.settings.public_base_url
    prefix = str(base).rstrip("/") if base is not None else ""
    return f"{prefix}/invite#token={raw_token}"


def domain_is_allowed(runtime: AuthRuntime, email_normalized: str) -> bool:
    """The §4.7 rule, applied to an invite. Shared with OAuth sign-in so the
    two doors into this deployment cannot disagree about who may come in."""

    return domain_allowed(email_normalized, runtime.settings.allowed_email_domains)


# --- cursors ---------------------------------------------------------


def encode_cursor(created_at: datetime, row_id: str) -> str:
    """One opaque ``(created_at, id)`` cursor for every admin list.

    The id is in the cursor because two rows can share a timestamp, and a
    cursor that ignored the tie would drop or repeat one of them.
    """

    return base64.urlsafe_b64encode(
        json.dumps([created_at.isoformat(), str(row_id)]).encode()
    ).decode()


def decode_cursor(cursor: str | None) -> tuple[datetime, str] | None:
    if not cursor:
        return None
    try:
        created_at, row_id = json.loads(base64.urlsafe_b64decode(cursor))
        return datetime.fromisoformat(created_at), str(row_id)
    except Exception as exc:  # noqa: BLE001 - an opaque cursor is client input
        raise InvalidCursorError("that cursor is not readable") from exc


# --- delivery --------------------------------------------------------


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
    # manual/sent/failed. Mapped rather than overloaded, so an alerting rule
    # matching `outcome="failure"` catches an undelivered invitation alongside
    # every other failure, and `delivery` keeps the specific word for a human
    # reading the record. `manual` maps to success: the system did exactly what
    # it was configured to do.
    audit(
        "admin.invite.deliver",
        request=request,
        outcome="failure" if report.outcome == "failed" else "success",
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
