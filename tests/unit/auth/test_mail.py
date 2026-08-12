"""Tier 1 — invitation delivery.

An invite URL is a credential in transit, so most of what matters here is what
delivery must NOT do: raise, leak the token into a log, or let an address end
its header and start another one.
"""

from __future__ import annotations

import logging
import smtplib
from datetime import UTC, datetime
from email.message import EmailMessage

import pytest

from ghsci.auth.mail import (
    HeaderInjectionError,
    Invitation,
    ManualInvitationDelivery,
    SmtpInvitationDelivery,
    build_invitation_delivery,
)
from ghsci.settings.deployment import MailSettings

pytestmark = pytest.mark.unit

_INVITE = Invitation(
    email="ada@example.org",
    invite_url="https://ghsci.example/invite#token=SECRET-TOKEN-VALUE",
    purpose="invite",
    expires_at=datetime(2027, 1, 1, 9, 0, tzinfo=UTC),
)

_SMTP = MailSettings.model_validate(
    {
        "mode": "smtp",
        "transport": "starttls",
        "host": "mail.example",
        "from_address": "noreply@ghsci.example",
    }
)


class _FakeSmtp:
    """Records what a real server would have been asked to do."""

    sent: list[EmailMessage] = []
    started_tls: list[bool] = []

    def __init__(self, host: str, port: int, timeout: float | None = None) -> None:
        self.host, self.port, self.timeout = host, port, timeout

    def __enter__(self) -> _FakeSmtp:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def starttls(self, context: object = None) -> None:
        type(self).started_tls.append(context is not None)

    def login(self, user: str, password: str) -> None:
        return None

    def send_message(self, message: EmailMessage) -> None:
        type(self).sent.append(message)


@pytest.fixture(autouse=True)
def _reset() -> None:
    _FakeSmtp.sent = []
    _FakeSmtp.started_tls = []


def test_manual_is_a_real_answer_not_a_stub() -> None:
    assert ManualInvitationDelivery().deliver(_INVITE) == "manual"


def test_mode_selects_the_implementation() -> None:
    assert isinstance(
        build_invitation_delivery(MailSettings()), ManualInvitationDelivery
    )
    assert isinstance(build_invitation_delivery(_SMTP), SmtpInvitationDelivery)


def test_a_message_carries_the_link_and_nothing_hand_assembled() -> None:
    SmtpInvitationDelivery(_SMTP, transport=_FakeSmtp).deliver(_INVITE)

    (message,) = _FakeSmtp.sent
    assert message["To"] == "ada@example.org"
    assert message["From"] == "noreply@ghsci.example"
    body = message.get_content()
    assert _INVITE.invite_url in body
    # The token rides in the FRAGMENT, so it never reaches a server log or a
    # Referer header on the way to the invite page.
    assert "#token=" in body
    assert "?token=" not in body


def test_starttls_negotiates_with_a_verifying_context() -> None:
    """`ssl.create_default_context()` checks hostname AND chain. Passing None
    here would silently accept any certificate."""

    SmtpInvitationDelivery(_SMTP, transport=_FakeSmtp).deliver(_INVITE)

    assert _FakeSmtp.started_tls == [True]


@pytest.mark.parametrize("field", ["recipient", "from_address"])
def test_a_line_break_in_an_address_is_refused(field: str) -> None:
    """Header injection: a newline ends the header and starts another one, and
    the recipient address arrives from an administrator typing into a form."""

    injected = "ada@example.org\r\nBcc: everyone@example.org"
    if field == "recipient":
        delivery = SmtpInvitationDelivery(_SMTP, transport=_FakeSmtp)
        invitation = Invitation(
            email=injected,
            invite_url=_INVITE.invite_url,
            purpose="invite",
            expires_at=datetime(2027, 1, 1, 9, 0, tzinfo=UTC),
        )
    else:
        delivery = SmtpInvitationDelivery(
            _SMTP.model_copy(update={"from_address": injected}), transport=_FakeSmtp
        )
        invitation = _INVITE

    # Refused inside `deliver`, which reports `failed` rather than raising...
    assert delivery.deliver(invitation) == "failed"
    assert _FakeSmtp.sent == [], "nothing may be sent once a header is suspect"
    # ...and the underlying check is a hard error, not a sanitize-and-continue.
    with pytest.raises(HeaderInjectionError):
        delivery._build(invitation)  # noqa: SLF001 - asserting the guard itself


def test_delivery_never_raises_and_never_logs_the_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Two properties in one failure, because they share a cause.

    The invite has ALREADY committed by the time delivery runs. Raising would
    read to the administrator as "that failed, try again" and produce a second
    invite for the same address. And the exception path is exactly where a
    careless `exception(..., url)` would put the token in a log.
    """

    class _Exploding(_FakeSmtp):
        def send_message(self, message: EmailMessage) -> None:
            raise smtplib.SMTPException("mail server is down")

    with caplog.at_level(logging.DEBUG):
        outcome = SmtpInvitationDelivery(_SMTP, transport=_Exploding).deliver(_INVITE)

    assert outcome == "failed"
    logged = caplog.text
    assert "SECRET-TOKEN-VALUE" not in logged
    assert _INVITE.invite_url not in logged
    assert "invitation delivery failed" in logged


def test_the_rendered_message_is_plain_text_only() -> None:
    """No HTML: no remote image to leak an open, and nothing for a mail client
    to render differently than intended."""

    SmtpInvitationDelivery(_SMTP, transport=_FakeSmtp).deliver(_INVITE)

    (message,) = _FakeSmtp.sent
    assert message.get_content_type() == "text/plain"
    assert not message.is_multipart()


def test_recovery_wording_differs_from_an_invitation() -> None:
    """They ask the recipient to do different things, and one of them is a
    password reset somebody may not have requested."""

    delivery = SmtpInvitationDelivery(_SMTP, transport=_FakeSmtp)
    delivery.deliver(_INVITE)
    delivery.deliver(
        Invitation(
            email="ada@example.org",
            invite_url=_INVITE.invite_url,
            purpose="account_recovery",
            expires_at=datetime(2027, 1, 1, 9, 0, tzinfo=UTC),
        )
    )

    invite_body, recovery_body = (m.get_content() for m in _FakeSmtp.sent)
    assert "invited" in invite_body
    assert "recover" in recovery_body
    assert "set a new password" in recovery_body


def test_a_half_configured_mail_server_fails_startup() -> None:
    """The OAuth-provider convention, for a stronger reason: an absent provider
    simply does not appear, whereas a mail server missing its host fails at the
    moment an administrator invites somebody — long after the deploy."""

    for broken in (
        {"mode": "smtp"},
        {"mode": "smtp", "transport": "tls", "host": "h"},
        {"mode": "smtp", "transport": "tls", "from_address": "a@b.example"},
    ):
        with pytest.raises(ValueError, match="requires"):
            MailSettings.model_validate(broken)


def test_username_and_password_must_arrive_together() -> None:
    with pytest.raises(ValueError, match="together"):
        MailSettings.model_validate({**_SMTP.model_dump(), "username": "u"})


def test_an_unencrypted_transport_takes_a_second_deliberate_act() -> None:
    """`plain_dev` sends credentials in clear text. One setting could be copied
    from a tutorial; two cannot be reached by accident."""

    base = {
        "mode": "smtp",
        "transport": "plain_dev",
        "host": "localhost",
        "from_address": "a@b.example",
    }
    with pytest.raises(ValueError, match="unencrypted"):
        MailSettings.model_validate(base)

    assert MailSettings.model_validate({**base, "allow_plain_dev": True}).transport == (
        "plain_dev"
    )


def test_the_password_does_not_appear_in_a_repr() -> None:
    """A startup diagnostic that prints the config must not print this."""

    settings = MailSettings.model_validate(
        {**_SMTP.model_dump(), "username": "u", "password": "hunter2"}
    )

    assert "hunter2" not in repr(settings)
    assert settings.password is not None
    assert settings.password.get_secret_value() == "hunter2"


def test_the_expiry_date_is_locale_free() -> None:
    """`%d %B %Y` renders the month in the SERVER's locale, so the same invite
    read differently depending on where it was sent from — and `01/02/2027` is
    two different days either side of the Atlantic."""

    SmtpInvitationDelivery(_SMTP, transport=_FakeSmtp).deliver(_INVITE)

    (message,) = _FakeSmtp.sent
    assert "2027-01-01 09:00 UTC" in message.get_content()


def test_the_subject_says_which_kind_of_mail_this_is() -> None:
    """A password reset titled "invitation" reads as spam to somebody who never
    asked to be invited anywhere."""

    delivery = SmtpInvitationDelivery(_SMTP, transport=_FakeSmtp)
    delivery.deliver(_INVITE)
    delivery.deliver(
        Invitation(
            email="ada@example.org",
            invite_url=_INVITE.invite_url,
            purpose="account_recovery",
            expires_at=datetime(2027, 1, 1, 9, 0, tzinfo=UTC),
        )
    )

    invite, recovery = _FakeSmtp.sent
    assert invite["Subject"] == "Your GHSCI invitation"
    assert recovery["Subject"] == "Reset your GHSCI password"


def test_a_resend_says_it_supersedes_the_earlier_mail() -> None:
    """A resend rotates the token, so the recipient may hold two mails that look
    alike while only one link works. The dead link's page cannot tell them which
    — `/invites/probe` answers one shape for expired, revoked and unknown — so
    the mail is the only place that can."""

    delivery = SmtpInvitationDelivery(_SMTP, transport=_FakeSmtp)
    delivery.deliver(_INVITE)
    delivery.deliver(
        Invitation(
            email="ada@example.org",
            invite_url=_INVITE.invite_url,
            purpose="invite",
            expires_at=datetime(2027, 1, 1, 9, 0, tzinfo=UTC),
            resend=True,
        )
    )

    first, resent = (m.get_content() for m in _FakeSmtp.sent)
    assert "no longer works" not in first
    assert "older link no longer works" in resent
