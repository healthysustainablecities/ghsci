"""Tier 1 — invitation delivery.

An invite URL is a credential in transit, so most of what matters here is what
delivery must NOT do: raise, leak the token into a log, or let an address end
its header and start another one.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import get_args

import pytest

from ghsci.api.app import build_auth_runtime
from ghsci.api.docs_app import documentation_auth_settings
from ghsci.auth.mail import (
    DeliveryError,
    DeliveryOutcome,
    DeliveryReport,
    HeaderInjectionError,
    Invitation,
    ManualInvitationDelivery,
    SmtpInvitationDelivery,
    build_invitation_delivery,
    signup_confirm_url,
)
from ghsci.settings.deployment import MailSettings
from tests._support.identity import auth_store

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
        # Explicit even though 587 IS the default: smtp mode requires it, so
        # that a `tls` deployment cannot inherit the starttls port and hang.
        "port": 587,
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
    assert ManualInvitationDelivery().deliver(_INVITE) == DeliveryReport("manual")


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
    # `%d %B %Y` renders the month in the SERVER's locale, and `01/02/2027` is
    # two different days either side of the Atlantic.
    assert "2027-01-01 09:00 UTC" in body
    # No HTML: no remote image to leak an open, and nothing for a mail client to
    # render differently than intended.
    assert message.get_content_type() == "text/plain"
    assert not message.is_multipart()
    # `ssl.create_default_context()` checks hostname AND chain. Passing None
    # would silently accept any certificate.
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
    assert delivery.deliver(invitation) == DeliveryReport(
        "relay_failed", "header_rejected"
    )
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
        report = SmtpInvitationDelivery(_SMTP, transport=_Exploding).deliver(_INVITE)

    assert report == DeliveryReport("relay_failed", "unknown")
    logged = caplog.text
    assert "SECRET-TOKEN-VALUE" not in logged
    assert _INVITE.invite_url not in logged
    assert "invitation delivery failed" in logged


# --- the bounded retry ------------------------------------------------


class _Clock:
    """A monotonic clock the test drives, so the retry DECISION is what gets
    asserted rather than the wall clock. A test that waited would be asserting
    `time.sleep`."""

    def __init__(self, *, step: float = 0.0) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        value = self.now
        self.now += self.step
        return value


def _failing_once(exc: BaseException) -> type[_FakeSmtp]:
    """Fails the first attempt at CONNECT — before the body is handed over.

    Deliberately not from `send_message`: a failure after transmission is never
    retried whatever its type, so raising there would make every test below
    pass on the transmitting flag instead of the property it names.
    """

    class _Flaky(_FakeSmtp):
        attempts = 0

        def __init__(self, host: str, port: int, timeout: float | None = None) -> None:
            type(self).attempts += 1
            if type(self).attempts == 1:
                raise exc
            super().__init__(host, port, timeout)

    return _Flaky


def test_a_transient_failure_is_retried_once_and_can_succeed() -> None:
    """The case the retry exists for: a refused connection or a relay that
    dropped the socket before the message was handed over."""

    sleeps: list[float] = []
    delivery = SmtpInvitationDelivery(
        _SMTP,
        transport=_failing_once(ConnectionRefusedError("nothing listening")),
        clock=_Clock(),
        sleep=sleeps.append,
    )

    assert delivery.deliver(_INVITE) == DeliveryReport("relay_sent")
    assert len(_FakeSmtp.sent) == 1
    # Paused first — without it the retry hits the same relay a millisecond
    # later and catches essentially nothing.
    assert sleeps == [0.25]


def test_a_relay_that_keeps_refusing_is_tried_exactly_twice() -> None:
    """The COUNT is the bound, not the budget. Real attempts consume socket
    time and so self-limit, but a relay failing instantly would spin on a
    budget check alone — and "self-limits in production" is a hope."""

    class _AlwaysRefuses(_FakeSmtp):
        attempts = 0

        def __init__(self, host: str, port: int, timeout: float | None = None) -> None:
            type(self).attempts += 1
            raise ConnectionRefusedError("nothing listening")

    delivery = SmtpInvitationDelivery(
        _SMTP,
        transport=_AlwaysRefuses,
        clock=_Clock(),
        sleep=lambda _seconds: None,
    )

    assert delivery.deliver(_INVITE) == DeliveryReport("relay_failed", "connect_failed")
    assert _AlwaysRefuses.attempts == 2


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (smtplib.SMTPAuthenticationError(535, b"bad password"), "auth_failed"),
        (smtplib.SMTPRecipientsRefused({}), "recipient_refused"),
        (smtplib.SMTPSenderRefused(550, b"no", "a@b.example"), "sender_refused"),
        (smtplib.SMTPDataError(554, b"rejected"), "server_error"),
        (ssl.SSLError("certificate verify failed"), "tls_failed"),
    ],
)
def test_the_failures_a_retry_would_make_worse_are_tried_once(
    failure: BaseException, code: str
) -> None:
    """Three bad logins is how a provider locks the account; a 550 at RCPT TO
    is a decision, not a hiccup; a cert mismatch retried just looks like a hang.

    And none of these can be reached with an `OSError` shorthand: EVERY
    `smtplib` exception subclasses `OSError`, as do `ssl.SSLError` and
    `TimeoutError` — so "retry OSError minus a carve-out" retries all of them.
    """

    sleeps: list[float] = []
    transport = _failing_once(failure)
    delivery = SmtpInvitationDelivery(
        _SMTP, transport=transport, clock=_Clock(), sleep=sleeps.append
    )

    assert delivery.deliver(_INVITE) == DeliveryReport("relay_failed", code)
    assert transport.attempts == 1
    assert sleeps == []


def test_an_unclassified_failure_is_not_retried() -> None:
    """The retry list is explicit in both directions: unlisted means "we do not
    know that trying again helps", and the honest answer is not to."""

    transport = _failing_once(smtplib.SMTPException("something else entirely"))
    delivery = SmtpInvitationDelivery(_SMTP, transport=transport, clock=_Clock())

    assert delivery.deliver(_INVITE) == DeliveryReport("relay_failed", "unknown")
    assert transport.attempts == 1


def test_a_drop_after_the_body_was_handed_over_is_never_retried() -> None:
    """`SMTPServerDisconnected` IS retryable — but only before transmission.

    A relay that accepts DATA, delivers, then drops before the final 250 raises
    it from a message that WAS sent. Retrying that delivers it twice.
    """

    class _DropsAfterData(_FakeSmtp):
        attempts = 0

        def send_message(self, message: EmailMessage) -> None:
            type(self).attempts += 1
            raise smtplib.SMTPServerDisconnected("connection closed")

    delivery = SmtpInvitationDelivery(_SMTP, transport=_DropsAfterData, clock=_Clock())

    assert delivery.deliver(_INVITE) == DeliveryReport("relay_failed", "server_error")
    assert _DropsAfterData.attempts == 1


def test_a_second_attempt_needs_budget_left_to_be_worth_starting() -> None:
    """What the budget actually bounds: whether another attempt STARTS.

    Not wall time — `smtplib`'s timeout is per socket operation, so connect,
    EHLO, STARTTLS, AUTH and DATA can each consume it and no ceiling on the
    call is achievable. And a retry begun with 10 ms left would fail as
    `timeout` whatever the real cause, which is worse than not retrying.
    """

    transient = ConnectionRefusedError("nothing listening")
    # `timeout_seconds` is 10; the first attempt burns 9.5 of it, leaving less
    # than the 0.25 pause plus the one-second floor.
    spent = SmtpInvitationDelivery(
        _SMTP,
        transport=_failing_once(transient),
        clock=_Clock(step=9.5),
        sleep=lambda _seconds: None,
    )
    assert spent.deliver(_INVITE) == DeliveryReport("relay_failed", "connect_failed")
    assert _FakeSmtp.sent == []

    # ...and with room to spare, the same failure is retried.
    roomy = SmtpInvitationDelivery(
        _SMTP,
        transport=_failing_once(transient),
        clock=_Clock(step=0.5),
        sleep=lambda _seconds: None,
    )
    assert roomy.deliver(_INVITE) == DeliveryReport("relay_sent")


def test_the_delivery_vocabularies_cannot_drift_apart() -> None:
    """Three copies exist — here, in storage, and as labels in the frontend.

    The two Python ones cannot import each other (storage owns what it
    persists; making `auth.mail` an import target for `storage/` would invert
    the layering), so containment is asserted instead. Storage may be WIDER:
    it carries `unknown`, which no delivery attempt produces.
    """

    from ghsci.storage.interfaces.identity import DeliveryErrorCode, DeliveryState

    assert set(get_args(DeliveryError)) == set(get_args(DeliveryErrorCode))
    assert set(get_args(DeliveryOutcome)) < set(get_args(DeliveryState))


def test_a_half_configured_mail_server_fails_startup() -> None:
    """The OAuth-provider convention, for a stronger reason: an absent provider
    simply does not appear, whereas a mail server missing its host fails at the
    moment an administrator invites somebody — long after the deploy."""

    for broken in (
        {"mode": "smtp"},
        {"mode": "smtp", "transport": "tls", "host": "h", "port": 465},
        {
            "mode": "smtp",
            "transport": "tls",
            "from_address": "a@b.example",
            "port": 465,
        },
    ):
        with pytest.raises(ValueError, match="requires"):
            MailSettings.model_validate(broken)


def test_the_port_must_be_stated_rather_than_inherited() -> None:
    """`port` has a working default, so it can never be *missing* — only
    inherited, which is the dangerous half. `tls` is implicit TLS on 465 and the
    default is 587, so a deployment that names the transport and says nothing
    about the port connects to the wrong one and hangs until the timeout with
    nothing in the log to explain it."""

    with pytest.raises(ValueError, match="port"):
        MailSettings.model_validate(
            {
                "mode": "smtp",
                "transport": "tls",
                "host": "mail.example",
                "from_address": "a@b.example",
            }
        )
    # A deliberate non-standard port is still fine: relays on 8465 are real, and
    # policing the pairing would reject a working deployment.
    assert (
        MailSettings.model_validate(
            {
                "mode": "smtp",
                "transport": "tls",
                "host": "mail.example",
                "from_address": "a@b.example",
                "port": 8465,
            }
        ).port
        == 8465
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("transport", "starttls"),
        ("host", "mail.example"),
        ("username", "u"),
        ("password", "p"),
    ],
)
def test_manual_mode_refuses_smtp_settings_rather_than_ignoring_them(
    field: str, value: str
) -> None:
    """The mirror image of the half-configured case. `manual` sends nothing, so
    an operator who set a host under it has no way to discover that except by
    noticing invitations never arrive — the same silent failure, pointing the
    other way."""

    with pytest.raises(ValueError, match="rejects"):
        MailSettings.model_validate({"mode": "manual", field: value})

    # The default stays valid: manual with nothing set is the shipped state.
    assert MailSettings().mode == "manual"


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
        "port": 1025,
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
    # They ask the recipient to do different things, and one of them is a
    # password reset somebody may not have requested.
    assert "invited" in invite.get_content()
    assert "recover" in recovery.get_content()
    assert "set a new password" in recovery.get_content()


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


# --- sign-up confirmation (spec 4a) ----------------------------------

_CONFIRM_URL = "https://ghsci.example/signup/confirm#token=RAW"


def _signup(email: str = "ada@example.org", url: str = _CONFIRM_URL) -> Invitation:
    return Invitation(
        email=email,
        invite_url=url,
        purpose="signup_confirmation",
        expires_at=datetime(2027, 1, 1, 9, 0, tzinfo=UTC),
    )


def _signup_parts(
    invitation: Invitation | None = None,
) -> tuple[EmailMessage, str, str]:
    SmtpInvitationDelivery(_SMTP, transport=_FakeSmtp).deliver(invitation or _signup())
    (message,) = _FakeSmtp.sent
    text = message.get_body(("plain",)).get_content()  # type: ignore[union-attr]
    html = message.get_body(("html",)).get_content()  # type: ignore[union-attr]
    return message, text, html


def test_signup_confirm_url_uses_fragment() -> None:
    class _S:
        public_base_url = "https://ghsci.example/"

    assert signup_confirm_url(_S(), "RAW") == _CONFIRM_URL  # type: ignore[arg-type]
    _S.public_base_url = None  # type: ignore[assignment]
    assert signup_confirm_url(_S(), "RAW") == "/signup/confirm#token=RAW"  # type: ignore[arg-type]


def test_smtp_subject_for_signup_confirmation() -> None:
    message, _, _ = _signup_parts()
    assert message["Subject"] == "Confirm your email address for GHSCI"
    assert message.get_content_type() == "multipart/alternative"


def test_render_signup_confirmation_wording() -> None:
    _, text, html = _signup_parts()
    sentences = [
        "Confirm your email address",
        "Thanks for creating a GHSCI account. To finish setting it up, confirm "
        "that ada@example.org is your email address.",
        "Confirm email address",
        "This link expires in 24 hours and can be used once.",
        "If you didn't create a GHSCI account, you can ignore this email. No "
        "account will be created.",
        "GHSCI · Global Healthy and Sustainable City Indicators · ghsci.example",
        "You received this email because ada@example.org was used to create an "
        "account.",
    ]
    for sentence in sentences:
        # The HTML part escapes the apostrophe; compare on the unescaped form.
        assert sentence in text.replace("\n", " ") or sentence in " ".join(text.split())
        assert sentence.replace("'", "&#x27;") in " ".join(html.split())
    assert _CONFIRM_URL in text and _CONFIRM_URL in html
    assert "2027" not in text and "2027" not in html
    # The HTML part needs a copyable fallback for its button; the text part
    # IS the link, so it prints it once.
    assert "Button not working? Copy this link into your browser:" in html
    assert "Button not working" not in text
    assert text.count(_CONFIRM_URL) == 1
    assert '<html lang="en">' in html


@pytest.mark.parametrize(
    ("purpose", "subject", "button"),
    [
        ("signup_existing_account", "You already have a GHSCI account", "Sign in"),
        ("password_reset", "Reset your GHSCI password", "Choose a new password"),
    ],
)
def test_account_mails(purpose: str, subject: str, button: str) -> None:
    url = "https://ghsci.example/somewhere#token=RAW"
    message, text, html = _signup_parts(
        Invitation(
            email="ada@example.org",
            invite_url=url,
            purpose=purpose,
            expires_at=datetime(2027, 1, 1, 9, 0, tzinfo=UTC),
        )
    )
    assert message["Subject"] == subject
    assert f"{button}:\n{url}\n" in text and f">{button}</a>" in html
    assert "you can ignore this email" in text and "ada@example.org" in text
    assert "http" not in html.lower().replace(url.lower(), "")


def test_signup_footer_without_a_public_host() -> None:
    _, text, _ = _signup_parts(_signup(url="/signup/confirm#token=RAW"))
    assert "GHSCI · Global Healthy and Sustainable City Indicators\n" in text


def test_signup_html_has_no_remote_resources() -> None:
    _, _, html = _signup_parts()
    lowered = html.lower()
    assert "<img" not in lowered and "src=" not in lowered
    assert "<link" not in lowered and "@import" not in lowered
    assert lowered.count("http") == lowered.count(_CONFIRM_URL.lower()) * 1
    assert "http" not in lowered.replace(_CONFIRM_URL.lower(), "")


def test_signup_needs_smtp_and_a_public_base_url(tmp_path: Path) -> None:
    """Sign-up mails a link; without a public host the link is a bare path a
    mail client cannot open, so sign-up stays off."""
    base = documentation_auth_settings(tmp_path / ".auth-enforced").model_copy(
        update={"public_base_url": "https://ghsci.example"}
    )
    with auth_store(tmp_path) as store:
        assert build_auth_runtime(base, store, _SMTP).signup_enabled is True
        no_host = base.model_copy(update={"public_base_url": None})
        assert build_auth_runtime(no_host, store, _SMTP).signup_enabled is False
        assert build_auth_runtime(base, store, MailSettings()).signup_enabled is False


def test_signup_html_escapes_email() -> None:
    _, _, html = _signup_parts(_signup(email='"><script>x</script>@example.org'))
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_invitation_mail_still_plain_text() -> None:
    SmtpInvitationDelivery(_SMTP, transport=_FakeSmtp).deliver(_INVITE)
    (message,) = _FakeSmtp.sent
    assert message.get_content_type() == "text/plain"
    assert not message.is_multipart()


def test_implicit_tls_checks_the_relays_certificate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`SMTP_SSL` without a context accepts any certificate: the invite link
    and the relay password would go to whoever answers on the port."""
    contexts: list[ssl.SSLContext | None] = []

    class _Recording(_FakeSmtp):
        def __init__(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            context: ssl.SSLContext | None = None,
        ) -> None:
            super().__init__(host, port, timeout)
            contexts.append(context)

    monkeypatch.setattr(smtplib, "SMTP_SSL", _Recording)
    settings = _SMTP.model_copy(update={"transport": "tls", "port": 465})

    assert SmtpInvitationDelivery(settings).deliver(_INVITE).outcome == "relay_sent"

    (context,) = contexts
    assert context is not None
    assert context.verify_mode is ssl.CERT_REQUIRED
    assert context.check_hostname
