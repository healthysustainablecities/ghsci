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
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from typing import Literal, Protocol

from ghsci.settings.deployment import MailSettings

_log = logging.getLogger("ghsci.auth.mail")

#: What the caller tells the administrator happened.
DeliveryOutcome = Literal["manual", "sent", "failed"]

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
    #: ``invite`` or ``account_recovery`` — the wording differs, and so does
    #: what the recipient is being asked to do.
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


class InvitationDelivery(Protocol):
    """How an invite reaches its recipient."""

    def deliver(self, invitation: Invitation) -> DeliveryOutcome:
        """Attempt delivery. NEVER raises: invite creation has already
        committed by the time this runs, and an exception here would turn a
        created invite into an error response the administrator reads as
        failure — so they would create a second one."""
        ...


class ManualInvitationDelivery:
    """The default. Sends nothing, and is honest about it.

    Not a no-op stub: "manual" is a real, supported answer, and the route hands
    the administrator a URL to pass on themselves."""

    def deliver(self, invitation: Invitation) -> DeliveryOutcome:
        return "manual"


def _render(invitation: Invitation, *, public_name: str) -> str:
    """Plain text. No HTML, so there is no remote image to leak an open, and
    nothing for a mail client to render differently than intended."""

    if invitation.purpose == "account_recovery":
        opening = (
            f"You asked to recover your {public_name} account, or an "
            "administrator did on your behalf."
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
        "It can be used once.\n\n"
        "If you were not expecting this, you can ignore this message — "
        "nothing happens until the link is opened.\n"
    )


class SmtpInvitationDelivery:
    """Sends over SMTP, using the standard library."""

    def __init__(
        self,
        settings: MailSettings,
        *,
        public_name: str = "GHSCI",
        transport: type[smtplib.SMTP] | None = None,
    ) -> None:
        self._settings = settings
        self._public_name = public_name
        # Injected for tests, exactly as `OAuthService` takes its http client.
        self._transport = transport

    def deliver(self, invitation: Invitation) -> DeliveryOutcome:
        try:
            message = self._build(invitation)
            self._send(message)
        except Exception:
            # Deliberately broad, and deliberately not re-raised. The invite
            # EXISTS; reporting an error would read as "that failed, try again"
            # and produce a second invite for the same address. The
            # administrator still has the URL.
            #
            # `exception()` is safe here only because nothing in this frame
            # holds the rendered message or the URL.
            _log.exception(
                "invitation delivery failed",
                extra={"event": "invite_delivery_failed", "component": "auth"},
            )
            return "failed"
        return "sent"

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
        subject = (
            f"Reset your {self._public_name} password"
            if invitation.purpose == "account_recovery"
            else f"Your {self._public_name} invitation"
        )
        message["Subject"] = _assert_header_safe(subject, field="subject")
        message.set_content(_render(invitation, public_name=self._public_name))
        return message

    def _send(self, message: EmailMessage) -> None:
        settings = self._settings
        host = settings.host or ""
        timeout = settings.timeout_seconds
        smtp_class = self._transport or (
            smtplib.SMTP_SSL if settings.transport == "tls" else smtplib.SMTP
        )
        # Verifies hostname AND certificate chain. `plain_dev` never reaches
        # here with a context because it never negotiates TLS at all — which is
        # why the settings refuse it outside a declared dev environment.
        context = ssl.create_default_context()
        if settings.transport == "tls":
            with smtp_class(host, settings.port, timeout=timeout) as client:
                self._authenticate(client)
                client.send_message(message)
            return
        with smtp_class(host, settings.port, timeout=timeout) as client:
            if settings.transport == "starttls":
                client.starttls(context=context)
            self._authenticate(client)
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
    "DeliveryOutcome",
    "HeaderInjectionError",
    "Invitation",
    "InvitationDelivery",
    "ManualInvitationDelivery",
    "SmtpInvitationDelivery",
    "build_invitation_delivery",
]
