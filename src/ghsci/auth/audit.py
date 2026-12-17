"""Structured authentication/administration audit events (§9.2).

One function, one logger, one record shape. The point of a single emitter is
not tidiness — it is that "no secrets in the audit trail" is a property you can
only *test* if there is exactly one place secrets could enter.

Every event carries: a stable event name, the acting identity, the target it
acted on, the request correlation id, and an outcome. Nothing else is
interpolated into the message; the fields ride in ``extra`` so a JSON log
handler emits them as fields and a plain one still prints them.

**What must never appear here**, and what ``test_audit_log_hygiene.py``
asserts: passwords, raw or hashed session ids, invite tokens, OAuth ``state``
or authorization codes, TOTP secrets or codes, recovery codes, personal access
tokens or their MACs (``test_personal_access_tokens.py``). Identifiers are
opaque UUIDs; an email appears only where the event is *about* an email
(inviting one), because an invite audit that cannot say who was invited records
nothing useful.

Retention follows the deployment's log retention (docs/DEPLOY.md): these are
application logs, not a separate store, deliberately — a second durable store
is a second thing to back up, secure and purge, for a volume that fits in
journald.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from starlette.requests import Request

_log = logging.getLogger("ghsci.auth.audit")

Outcome = Literal["success", "failure", "denied"]

#: Field names an audit record may carry. Anything else is dropped rather than
#: logged: a caller that grows a new field must add it here deliberately, which
#: is the review point where "should this be in the audit trail?" gets asked.
_ALLOWED_FIELDS = frozenset(
    {
        "actor_id",
        "target_id",
        "target_email",
        "provider",
        "project_id",
        "operation_id",
        "reason",
        "role",
        "purpose",
        "request_id",
        # What delivery actually did — `manual`, `sent` or `failed`. Distinct
        # from `outcome`, which says whether the ACT succeeded: a `manual`
        # deployment sending nothing is a success that sent no mail, and one
        # word cannot carry both. The failure's error code rides on `reason`.
        "delivery",
        # Personal access tokens (§4.10): which token acted — its row id, never
        # the token — with what scopes, on which `METHOD /path/{template}`.
        # With `actor_id`, every token event is keyed by token and by user.
        "token_id",
        "scopes",
        "operation",
        # How an account was created: `approved_email` when an OAuth sign-in
        # redeemed the invitation held for its verified address, not a link.
        "via",
        # A bulk approval's tally: how many addresses got each outcome.
        "outcomes",
    }
)


def audit(
    event: str,
    *,
    outcome: Outcome = "success",
    request: Request | None = None,
    **fields: Any,
) -> None:
    """Emit one audit record. Never raises.

    ``event`` is a stable dotted name (``auth.login``, ``admin.user.disable``,
    ``ownership.transfer``, ``auth.activation``) — stable because alerting
    rules match on it, so renaming one is a breaking change to somebody's
    dashboard.

    An audit write that fails must not fail the operation being audited: a
    logging handler that throws would otherwise turn a successful password
    change into a 500 *and* lose the record.
    """

    payload: dict[str, Any] = {
        key: value
        for key, value in fields.items()
        if key in _ALLOWED_FIELDS and value is not None
    }
    if request is not None:
        request_id = getattr(request.state, "request_id", None)
        if request_id:
            payload["request_id"] = request_id
    payload["event"] = event
    payload["outcome"] = outcome
    try:
        _log.info("%s %s", event, outcome, extra={"audit": payload})
    except Exception:  # noqa: BLE001 - auditing must never break the audited op
        pass


__all__ = ["Outcome", "audit"]
