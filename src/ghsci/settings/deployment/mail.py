"""Outbound mail (SMTP) deployment settings."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from ghsci.settings.deployment._shared import _named


class MailSettings(BaseModel):
    """Invitation delivery (21_MULTI_USER.md §9).

    A **declared** section, not an ad-hoc one: ``DeploymentConfig`` is
    ``extra="forbid"``, so an undeclared ``GHSCI_MAIL__*`` would be rejected at
    startup rather than quietly ignored.

    Mode and transport are ORTHOGONAL. ``mode`` answers "do we send email at
    all"; ``transport`` answers "how", and only matters in ``smtp`` mode.
    Collapsing them into one enum makes "manual" and "unencrypted" adjacent
    values of the same setting, which is how somebody ends up one typo away
    from sending credentials in clear text.
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["manual", "smtp"] = "manual"
    """``manual`` (default) hands the administrator a URL to pass on
    themselves. Shipping SMTP off by default means a deployment cannot leak
    invitations through a mail server nobody configured on purpose."""

    transport: Literal["tls", "starttls", "plain_dev"] | None = None
    """Required in ``smtp`` mode. ``tls`` is implicit TLS (port 465),
    ``starttls`` upgrades an open connection (587). ``plain_dev`` encrypts
    NOTHING and is refused outside a declared development environment."""

    host: str | None = None
    port: int = Field(default=587, ge=1, le=65535)
    """Required EXPLICITLY in ``smtp`` mode, default or not. Conventionally 465
    for ``tls`` and 587 for ``starttls``, and the default is one of those — so
    a deployment that sets ``transport='tls'`` and says nothing about the port
    inherits 587 and hangs until the timeout with no diagnostic. Inheriting the
    wrong half of a pair is the failure this forbids; a deliberate 8465 is
    still allowed, because relays on non-standard ports are real."""

    username: str | None = None
    password: SecretStr | None = None
    """API-only secret: plain ``SecretStr`` so it cannot be printed by an
    accidental ``repr`` or serialized into worker jobs."""

    from_address: str | None = None
    timeout_seconds: float = Field(default=10.0, gt=0)
    """The per-socket-operation timeout, and the budget for STARTING attempts.

    Not a ceiling on wall time, and stating it as one would be a promise the
    standard library does not keep: ``smtplib.SMTP(..., timeout=)`` applies per
    socket operation, so connect, EHLO, STARTTLS, AUTH and DATA can each
    consume it. The honest worst case for one delivery is roughly
    ``2 x timeout_seconds x protocol steps``, plus a 250 ms pause between
    attempts — the retry is bounded at two, and a second one only starts with
    at least a second of budget left.

    What the value does bound is how long an administrator waits before the
    answer comes back. Delivery happens after the invite has already committed,
    so exhausting it costs the message, never the invite.
    """

    allow_plain_dev: bool = False
    """Explicit opt-in for ``transport="plain_dev"``. Two settings rather than
    one: an unencrypted transport should take a deliberate second act, not a
    single value somebody copied from a tutorial."""

    @model_validator(mode="after")
    def _validate_smtp(self) -> MailSettings:
        """A half-configured mail server FAILS STARTUP.

        The same convention as a half-configured OAuth provider (§4.6a), and
        for a stronger reason: a provider that is absent simply does not
        appear, whereas a mail server missing its host fails at the moment an
        administrator invites somebody — long after the deploy that broke it.
        """

        if self.mode != "smtp":
            # Not merely ignored. A deployment carrying SMTP settings under
            # `manual` sends nothing, and the operator who set GHSCI_MAIL__HOST
            # has no way to discover that except by noticing invitations never
            # arrive — which is the same silent failure the `smtp` branch below
            # exists to prevent, pointing the other way.
            #
            # `is not None` here, `not value` there, and the difference is load
            # bearing: an explicitly EMPTY host is a misconfiguration under
            # `smtp` but not something to complain about under `manual`.
            configured = _named(
                ("transport", self.transport),
                ("host", self.host),
                ("username", self.username),
                ("password", self.password),
                keep=lambda value: value is not None,
            )
            if configured:
                raise ValueError(
                    "mail.mode='manual' sends nothing, so it rejects "
                    + ", ".join(configured)
                    + "; set mail.mode='smtp' to use them"
                )
            return self
        missing = _named(
            ("transport", self.transport),
            ("host", self.host),
            ("from_address", self.from_address),
            keep=lambda value: not value,
        )
        # `port` has a usable default, so it can never be "missing" — it can
        # only be inherited, which is the dangerous case. Stated here rather
        # than smuggled through the filter above as a falsy value: the condition
        # is about whether the operator SAID anything, which no predicate over
        # the value itself can express.
        if "port" not in self.model_fields_set:
            missing.append("port")
        if missing:
            raise ValueError("mail.mode='smtp' requires " + ", ".join(sorted(missing)))
        if self.transport == "plain_dev" and not self.allow_plain_dev:
            raise ValueError(
                "mail.transport='plain_dev' sends credentials unencrypted; set "
                "mail.allow_plain_dev=true to confirm this is a development "
                "deployment"
            )
        if (self.username is None) != (self.password is None):
            raise ValueError("mail username and password must be set together")
        return self
