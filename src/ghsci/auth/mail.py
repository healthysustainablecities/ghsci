"""Invitation delivery (21_MULTI_USER.md §9).

An invite is a credential. Sending one by email is optional — a small
deployment hands the URL over in person or in Slack — so delivery is a seam
with two implementations rather than a hard dependency on a mail server:

* :class:`ManualInvitationDelivery` (default) sends nothing and says so. The
  administrator already has the URL in the response.
* :class:`SmtpInvitationDelivery` sends it, over the standard library's
  ``smtplib``. **No new dependency**: an ESP SDK for one plain-text message a
  week would be a supply-chain edge nobody is watching.

Same injectable shape as ``OAuthService`` — the transport is constructor
state, so a test substitutes it without a network or a monkeypatch.

Three things this module is careful about, because an invite URL is a
credential in transit:

**The token never enters a log.** Not the URL, not the rendered message, not
at DEBUG. The audit trail records that delivery was attempted and to which
address, never what was sent.

**Headers are built, not concatenated.** ``EmailMessage`` encodes them; a
hand-assembled ``To:`` with a newline in the address is header injection, and
that address arrives from an administrator typing into a form.

**TLS verifies.** ``ssl.create_default_context()`` checks hostname AND
certificate, and ``plain_dev`` — the only mode that does neither — refuses to
run outside an explicitly declared development environment.

A failed send is retried **once**, and only for the failures where a retry can
help — a refused connection, a DNS blip, a relay that dropped the socket before
the message was handed over. Not a queue and not a worker: an outbox that
re-sends from a background loop has no actor and no request id for the audit
record, and a deployment that fixes its SMTP config would emit a burst of
stale invitations. One in-request retry catches the transient case; anything
that survives it is a state an administrator can see and press Resend on.

**The sign-up confirmation is the one exception on two counts.** It is
multipart — a plain-text part and an HTML part with a button, inline styles
only and no images or remote resources, so nothing in it can report an open —
and it is the one message sent from a background task
(``routes/auth._send_signup_mail``) rather than in the request. That is
deliberate: ``POST /auth/signup`` answers the same 202 for every address, and
sending inline would make the response time say whether the address is
approved. The task writes its own ``auth.signup.mail`` audit record, so a
failed send is still visible; the colleague simply asks again.
"""

from __future__ import annotations

import html
import logging
import smtplib
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from functools import partial
from typing import Literal, Protocol
from urllib.parse import urlsplit

from ghsci.settings.deployment import AuthSettings, MailSettings

_log = logging.getLogger("ghsci.auth.mail")

#: What the caller tells the administrator happened.
#:
#: Named for the RELAY, not for delivery. A plain ``sent`` claimed something no
#: deployment here can observe: SMTP tells us a relay accepted the message and
#: nothing after that, and in ``manual`` mode nothing is sent at all. Both
#: overstatements reached the console as the word "Emailed".
DeliveryOutcome = Literal["manual", "relay_sent", "relay_failed"]

#: Why it failed, as a CLOSED vocabulary — never the mail server's own text.
#: The audit trail keeps an allow-list for exactly this reason ("no secrets in
#: the archive" is only testable when the set is finite), and this one is also
#: persisted, with a longer retention than the log. Mirrors
#: ``storage.interfaces.identity.DeliveryErrorCode``; a unit test pins the two
#: together, since neither layer may import the other.
DeliveryError = Literal[
    "connect_failed",
    "tls_failed",
    "auth_failed",
    "recipient_refused",
    "sender_refused",
    "timeout",
    "header_rejected",
    "server_error",
    "unknown",
]

#: Bans CR and LF anywhere in an address or subject. This is the whole of
#: header injection: a newline ends the header and starts another one, so
#: ``a@b.example\\r\\nBcc: everyone@c.example`` becomes a second header.
_HEADER_FORBIDDEN = ("\r", "\n")


class HeaderInjectionError(ValueError):
    """A value that would have ended its header and started another one."""


def _assert_header_safe(value: str, *, field: str) -> str:
    if any(char in value for char in _HEADER_FORBIDDEN):
        raise HeaderInjectionError(f"{field} contains a line break")
    return value


@dataclass(frozen=True)
class Invitation:
    """What a delivery needs. Deliberately not the ``AuthInvite`` row: the raw
    token exists only in memory on the creation path, and nothing that reaches
    here should be able to read one back out of the database."""

    email: str
    invite_url: str
    #: ``invite``, ``account_recovery``, or one of ``_account_copy``'s — the
    #: wording differs, and so does what the recipient is being asked to do.
    purpose: str
    #: The instant, not a rendered string. Formatting belongs in ``_render``,
    #: where there is one of it: the caller used to pass ``strftime("%d %B %Y")``,
    #: whose month name follows the server's locale, so the same invite read
    #: differently depending on where it was sent from.
    expires_at: datetime
    #: True when this link supersedes one already sent. The recipient may be
    #: holding two mails that look identical, and ``/invites/probe`` answers one
    #: shape for expired/revoked/unknown (no oracle, §4.5) — so the mail itself
    #: is the only place that can say which link still works.
    resend: bool = False


def _page_url(settings: AuthSettings, path: str) -> str:
    base = settings.public_base_url
    prefix = str(base).rstrip("/") if base is not None else ""
    return f"{prefix}{path}"


def invite_url(settings: AuthSettings, raw: str) -> str:
    """The link for an invite token. Fragment form (§4.5): the token never
    reaches any server log."""

    return _page_url(settings, f"/invite#token={raw}")


def signup_confirm_url(settings: AuthSettings, raw: str) -> str:
    """The link in the sign-up confirmation mail. Fragment form, like invites."""

    return _page_url(settings, f"/signup/confirm#token={raw}")


def password_reset_url(settings: AuthSettings, raw: str) -> str:
    """The link in the password reset mail. Fragment form, like invites."""

    return _page_url(settings, f"/reset-password#token={raw}")


def login_url(settings: AuthSettings) -> str:
    return _page_url(settings, "/login")


@dataclass(frozen=True)
class DeliveryReport:
    """What happened, in the two granularities the callers need.

    ``outcome`` is what the administrator is told and what the API returns;
    ``error`` is what the invite row and the audit record keep. Splitting them
    is what lets the wire contract stay a three-value enum while the stored
    reason gets specific enough to act on — ``recipient_refused`` in particular
    is the only bounce signal a deployment without bounce processing can ever
    receive.

    ``relay_sent`` is the strongest claim available and it is still weak: the
    relay accepted the message. There is no bounce processing, so a message
    binned by a recipient's filter is indistinguishable from a read one, and
    nothing in this codebase may say "delivered".
    """

    outcome: DeliveryOutcome
    error: DeliveryError | None = None


class InvitationDelivery(Protocol):
    """How an invite reaches its recipient."""

    def deliver(self, invitation: Invitation) -> DeliveryReport:
        """Attempt delivery. NEVER raises: invite creation has already
        committed by the time this runs, and an exception here would turn a
        created invite into an error response the administrator reads as
        failure — so they would create a second one."""
        ...


class ManualInvitationDelivery:
    """The default. Sends nothing, and is honest about it.

    Not a no-op stub: "manual" is a real, supported answer, and the route hands
    the administrator a URL to pass on themselves."""

    def deliver(self, invitation: Invitation) -> DeliveryReport:
        return DeliveryReport("manual")


def _render(invitation: Invitation, *, public_name: str) -> str:
    """Plain text. No HTML, so there is no remote image to leak an open, and
    nothing for a mail client to render differently than intended."""

    if invitation.purpose == "account_recovery":
        opening = (
            f"You asked to recover your {public_name} account, or an "
            "administrator did so on your behalf."
        )
        action = "Use this link to set a new password:"
    else:
        opening = f"You have been invited to {public_name}."
        action = "Use this link to set up your account:"
    # A resend mints a NEW token and kills the previous one. The recipient may
    # hold both mails, and the dead link's page cannot tell them which is which
    # — it answers the same way for "expired", "revoked" and "never existed".
    superseded = (
        "This replaces any earlier invitation from us — the older link no "
        "longer works.\n\n"
        if invitation.resend
        else ""
    )
    # ISO-ish, and locale-free. `%B` is the server's month name, and `01/02`
    # means two different days depending on the reader's continent.
    expires = f"{invitation.expires_at:%Y-%m-%d %H:%M} UTC"
    return (
        f"{opening}\n\n"
        f"{superseded}"
        f"{action}\n\n"
        f"{invitation.invite_url}\n\n"
        f"The link expires {expires}. "
        # "can be used once" reads as reassurance that it works. The point is
        # the restriction: a second use fails, and somebody who opens it twice
        # needs to know that is expected rather than a fault.
        "It can only be used once.\n\n"
        "If you were not expecting this, you can ignore this message — "
        "nothing happens until the link is opened.\n"
    )


@dataclass(frozen=True)
class _Copy:
    """The words of one account mail; the layout is shared."""

    subject: str
    heading: str
    body: str
    button: str
    #: How long the link works, or what else to know about it.
    note: str
    ignore: str
    reason: str


def _account_copy(invitation: Invitation, *, public_name: str) -> _Copy | None:
    """The copy for the mails people cause themselves on the sign-in page;
    ``None`` for an administrator's invitation or recovery."""

    email = invitation.email
    if invitation.purpose == "signup_confirmation":
        return _Copy(
            subject=f"Confirm your email address for {public_name}",
            heading="Confirm your email address",
            body=(
                f"Thanks for creating a {public_name} account. To finish setting "
                f"it up, confirm that {email} is your email address."
            ),
            button="Confirm email address",
            note="This link expires in 24 hours and can be used once.",
            ignore=(
                f"If you didn't create a {public_name} account, you can ignore "
                "this email. No account will be created."
            ),
            reason=(
                f"You received this email because {email} was used to create an "
                "account."
            ),
        )
    if invitation.purpose == "signup_existing_account":
        return _Copy(
            subject=f"You already have a {public_name} account",
            heading="You already have an account",
            body=(
                f"Someone, probably you, tried to create a {public_name} account "
                f"with {email}. You already have one, so sign in instead."
            ),
            button="Sign in",
            note=(
                "Your password hasn't changed. If you don't remember it, "
                'choose "Forgot password?" on the sign-in page.'
            ),
            ignore=(
                "If this wasn't you, you can ignore this email. Nothing about "
                "your account has changed."
            ),
            reason=(
                f"You received this email because {email} was used to create an "
                "account."
            ),
        )
    if invitation.purpose == "password_reset":
        return _Copy(
            subject=f"Reset your {public_name} password",
            heading="Reset your password",
            body=(
                f"We received a request to reset the password of the {public_name} "
                f"account for {email}."
            ),
            button="Choose a new password",
            note="This link expires in 1 hour and can be used once.",
            ignore=(
                "If you didn't ask for this, you can ignore this email. Your "
                "password stays the same."
            ),
            reason=(
                f"You received this email because a password reset was requested "
                f"for {email}."
            ),
        )
    return None


def _render_account(
    invitation: Invitation, copy: _Copy, *, public_name: str
) -> tuple[str, str]:
    """Plain-text and HTML parts of an account mail (spec 4a).

    HTML is inline-styled with no images or remote resources, so nothing in the
    mail can report an open; the button's link is its only URL. The host in the
    footer is read from the link itself (it is built from ``public_base_url``).
    """

    url = invitation.invite_url
    host = urlsplit(url).netloc
    fallback = "Button not working? Copy this link into your browser:"
    footer = "GHSCI · Global Healthy and Sustainable City Indicators" + (
        f" · {host}" if host else ""
    )
    text = (
        # The URL once: in plain text it already is the fallback.
        f"{copy.heading}\n\n{copy.body}\n\n{copy.button}:\n{url}\n\n"
        f"{copy.note}\n\n{copy.ignore}\n\n--\n{footer}\n{copy.reason}\n"
    )
    e = html.escape
    page = (
        '<div style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;'
        'max-width:480px;margin:0 auto;padding:24px;color:#1f2328;line-height:1.5">'
        f'<h1 style="font-size:22px;margin:0 0 16px">{e(copy.heading)}</h1>'
        f'<p style="margin:0 0 24px">{e(copy.body)}</p>'
        f'<p style="margin:0 0 24px"><a href="{e(url)}" style="display:inline-block;'
        "background:#1f6feb;color:#ffffff;text-decoration:none;padding:12px 24px;"
        f'border-radius:6px;font-weight:600">{e(copy.button)}</a></p>'
        f'<p style="margin:0 0 16px;color:#57606a">{e(copy.note)}</p>'
        f'<p style="margin:0 0 4px;color:#57606a">{e(fallback)}</p>'
        f'<p style="margin:0 0 24px;word-break:break-all;font-size:13px">{e(url)}</p>'
        f'<p style="margin:0 0 24px;color:#57606a">{e(copy.ignore)}</p>'
        '<hr style="border:0;border-top:1px solid #d0d7de;margin:0 0 16px">'
        f'<p style="margin:0;font-size:12px;color:#6e7781">{e(footer)}<br>'
        f"{e(copy.reason)}</p></div>"
    )
    return text, f'<!DOCTYPE html><html lang="en"><body>{page}</body></html>'


# --- classification --------------------------------------------------
#
# ORDER IS THE DESIGN, and there is no `OSError` shorthand available: EVERY
# `smtplib` exception subclasses `OSError` (via `SMTPException`), as do
# `ssl.SSLError`, `socket.gaierror` and `TimeoutError`. So "retry OSError minus
# a carve-out" retries hard 550s and repeated bad logins. Never-retry is tested
# FIRST and explicitly; retry is explicit too; anything unlisted is not retried.

#: Retrying these makes things worse, not slower. Three bad logins is how a
#: provider locks the account; a cert mismatch retried just looks like a hang;
#: a 550 at RCPT TO is a decision, not a hiccup.
_NEVER_RETRY: tuple[type[BaseException], ...] = (
    smtplib.SMTPAuthenticationError,
    smtplib.SMTPNotSupportedError,
    smtplib.SMTPSenderRefused,
    smtplib.SMTPRecipientsRefused,
    smtplib.SMTPHeloError,
    smtplib.SMTPDataError,
    ssl.SSLError,
    HeaderInjectionError,
)

#: Transient by nature: the connection never got established, or the relay
#: dropped it before the message was handed over.
_RETRY: tuple[type[BaseException], ...] = (
    ConnectionRefusedError,
    # `socket.timeout` is this exact object on 3.12+; naming both would be one
    # name for one class.
    TimeoutError,
    socket.gaierror,
    smtplib.SMTPConnectError,
    smtplib.SMTPServerDisconnected,
)

#: First match wins, so subclasses precede their bases.
_ERROR_CODES: tuple[tuple[type[BaseException], DeliveryError], ...] = (
    (HeaderInjectionError, "header_rejected"),
    (smtplib.SMTPAuthenticationError, "auth_failed"),
    (smtplib.SMTPRecipientsRefused, "recipient_refused"),
    (smtplib.SMTPSenderRefused, "sender_refused"),
    (smtplib.SMTPConnectError, "connect_failed"),
    (smtplib.SMTPDataError, "server_error"),
    (smtplib.SMTPHeloError, "server_error"),
    (smtplib.SMTPNotSupportedError, "server_error"),
    (smtplib.SMTPServerDisconnected, "server_error"),
    (ssl.SSLError, "tls_failed"),
    (TimeoutError, "timeout"),
    (ConnectionRefusedError, "connect_failed"),
    (socket.gaierror, "connect_failed"),
)

#: Long enough that the retry is not simply the same failure 1 ms later, short
#: enough that it does not dominate the budget.
_RETRY_SLEEP_S = 0.25
#: A second attempt below this gets a socket timeout too short to be a real
#: try, and its failure would then be classified `timeout` whatever the actual
#: cause. Not attempting is more honest than attempting badly.
_MIN_ATTEMPT_BUDGET_S = 1.0
#: One retry, and the count is the bound — not the budget. Real attempts
#: consume socket time and so self-limit, but "self-limits in production" is a
#: hope, and a relay failing instantly would loop on it. Beyond two, an admin
#: pressing Resend is the better mechanism: it has an actor and an audit trail.
_MAX_ATTEMPTS = 2


def _classify(exc: BaseException) -> DeliveryError:
    for kind, code in _ERROR_CODES:
        if isinstance(exc, kind):
            return code
    return "unknown"


@dataclass
class _Attempt:
    """Whether the message body was handed over on this attempt.

    A relay that accepts ``DATA``, delivers, then drops before the final 250
    raises ``SMTPServerDisconnected`` from a message that WAS delivered.
    Retrying that sends it twice, so the flag is set immediately before
    ``send_message`` and a failure after it is never retried.
    """

    transmitting: bool = False


class SmtpInvitationDelivery:
    """Sends over SMTP, using the standard library."""

    def __init__(
        self,
        settings: MailSettings,
        *,
        public_name: str = "GHSCI",
        transport: type[smtplib.SMTP] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings
        self._public_name = public_name
        # Injected for tests, exactly as `OAuthService` takes its http client.
        self._transport = transport
        # Same treatment for time: the retry decision is what needs asserting,
        # and a test that asserts it by actually waiting asserts the wall clock
        # instead.
        self._clock = clock
        self._sleep = sleep

    def deliver(self, invitation: Invitation) -> DeliveryReport:
        # The budget bounds how many attempts START, and nothing more. It is
        # NOT a ceiling on wall time and must not be described as one:
        # `smtplib`'s `timeout` is per socket operation, so connect, EHLO,
        # STARTTLS, AUTH and DATA can each consume it. See
        # `MailSettings.timeout_seconds` for the real worst case.
        deadline = self._clock() + self._settings.timeout_seconds
        remaining = _MAX_ATTEMPTS - 1
        while True:
            attempt = _Attempt()
            try:
                message = self._build(invitation)
                self._send(message, attempt)
            except Exception as exc:
                # Deliberately broad, and deliberately not re-raised. The
                # invite EXISTS; reporting an error would read as "that failed,
                # try again" and produce a second invite for the same address.
                # The administrator still has the URL.
                #
                # `exception()` is safe here only because nothing in this frame
                # holds the rendered message or the URL. The text is unchanged
                # from before the retry loop — the audit hygiene suite matches
                # on it.
                _log.exception(
                    "invitation delivery failed",
                    extra={"event": "invite_delivery_failed", "component": "auth"},
                )
                if remaining and self._retry_now(exc, attempt, deadline):
                    remaining -= 1
                    continue
                return DeliveryReport("relay_failed", _classify(exc))
            return DeliveryReport("relay_sent")

    def _retry_now(
        self, exc: BaseException, attempt: _Attempt, deadline: float
    ) -> bool:
        if attempt.transmitting:
            return False
        if isinstance(exc, _NEVER_RETRY) or not isinstance(exc, _RETRY):
            return False
        # Charged against the budget, so the sleep cannot push the second
        # attempt past a bound it was meant to respect.
        if self._clock() + _RETRY_SLEEP_S + _MIN_ATTEMPT_BUDGET_S > deadline:
            return False
        self._sleep(_RETRY_SLEEP_S)
        return True

    def _build(self, invitation: Invitation) -> EmailMessage:
        settings = self._settings
        message = EmailMessage()
        # Validated before assignment, not after: `EmailMessage` would happily
        # carry a folded value, and the recipient address comes from an
        # administrator typing into a form.
        message["To"] = _assert_header_safe(invitation.email, field="recipient")
        message["From"] = _assert_header_safe(
            settings.from_address or "", field="from_address"
        )
        # Purpose-aware. A password reset titled "invitation" reads as spam to
        # somebody who never asked to be invited anywhere — and recovery is the
        # case where the recipient is most likely to be alarmed by the mail.
        copy = _account_copy(invitation, public_name=self._public_name)
        if copy is not None:
            subject = copy.subject
        elif invitation.purpose == "account_recovery":
            subject = f"Reset your {self._public_name} password"
        else:
            subject = f"Your {self._public_name} invitation"
        message["Subject"] = _assert_header_safe(subject, field="subject")
        if copy is not None:
            text, page = _render_account(
                invitation, copy, public_name=self._public_name
            )
            message.set_content(text)
            message.add_alternative(page, subtype="html")
        else:
            message.set_content(_render(invitation, public_name=self._public_name))
        return message

    def _send(self, message: EmailMessage, attempt: _Attempt) -> None:
        settings = self._settings
        host = settings.host or ""
        timeout = settings.timeout_seconds
        # Verifies hostname AND certificate chain. `plain_dev` never reaches
        # here with a context because it never negotiates TLS at all — which is
        # why the settings refuse it outside a declared dev environment.
        context = ssl.create_default_context()
        if settings.transport == "tls":
            # The context must be passed: without one `SMTP_SSL` builds its
            # own, which checks neither the chain nor the host name.
            connect = self._transport or partial(smtplib.SMTP_SSL, context=context)
            with connect(host, settings.port, timeout=timeout) as client:
                self._authenticate(client)
                attempt.transmitting = True
                client.send_message(message)
            return
        with (self._transport or smtplib.SMTP)(
            host, settings.port, timeout=timeout
        ) as client:
            if settings.transport == "starttls":
                client.starttls(context=context)
            self._authenticate(client)
            attempt.transmitting = True
            client.send_message(message)

    def _authenticate(self, client: smtplib.SMTP) -> None:
        settings = self._settings
        if settings.username and settings.password is not None:
            client.login(settings.username, settings.password.get_secret_value())


def build_invitation_delivery(
    settings: MailSettings, *, public_name: str = "GHSCI"
) -> InvitationDelivery:
    """The one place mode becomes an implementation."""

    if settings.mode == "smtp":
        return SmtpInvitationDelivery(settings, public_name=public_name)
    return ManualInvitationDelivery()


__all__ = [
    "DeliveryError",
    "DeliveryOutcome",
    "DeliveryReport",
    "HeaderInjectionError",
    "Invitation",
    "InvitationDelivery",
    "ManualInvitationDelivery",
    "SmtpInvitationDelivery",
    "build_invitation_delivery",
    "login_url",
    "password_reset_url",
    "signup_confirm_url",
]
