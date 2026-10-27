"""``/api/v1/privacy`` — what the privacy notice is rendered from (SEC-6).

PUBLIC and mounted in every mode: the people the notice is for include the
ones the access-request form asks for an address, who have no account yet, and
a ``disabled`` deployment still keeps logs.

Two kinds of statement, kept apart in the response because they have different
authors:

- ``operator`` is what whoever runs this deployment has configured
  (``GHSCI_PRIVACY__*``). A field they left unset is ``null``, and the page
  says so — "the operator of this deployment has not stated …" — rather than
  guessing at a controller, a legal basis or a retention it cannot see.
- everything else is what the application does, read from the settings the
  code enforces: how long a session lives, when handled access requests and
  expired invitations are swept, which sign-in providers can receive data,
  whether invitations go through a mail relay.
"""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from ghsci.api.auth_dependencies import get_auth_runtime
from ghsci.api.dependencies import get_deployment
from ghsci.auth.mail import ManualInvitationDelivery
from ghsci.auth.sessions import SESSION_SWEEP_INTERVAL_S
from ghsci.settings.deployment import GeocodingSettings, PrivacySettings

router = APIRouter(prefix="/api/v1/privacy", tags=["privacy"])


class PrivacyOperator(BaseModel):
    """What the operator has stated. ``null`` means they have not."""

    model_config = ConfigDict(extra="forbid")

    controller_name: str | None
    controller_contact: str | None
    dpo_contact: str | None
    hosting_provider: str | None
    supervisory_authority: str | None
    legal_basis: str | None
    third_country_transfers: str | None
    log_retention_days: int | None
    access_log_addresses: Literal["network", "full"] | None
    backup_retention_days: int | None


class PrivacyRetention(BaseModel):
    """The retention the code enforces on account data, from its settings."""

    model_config = ConfigDict(extra="forbid")

    session_idle_ttl_s: int
    session_absolute_ttl_s: int
    admin_session_idle_ttl_s: int
    admin_session_absolute_ttl_s: int
    #: How often expired and revoked sessions are deleted while the API runs.
    expired_session_sweep_s: int
    invite_ttl_s: int
    #: An invitation never accepted is deleted this long after it expired.
    #: Accepted ones are kept: they record who vouched for whom.
    invite_retention_days: int
    #: A HANDLED request is deleted this long after it was handled. A pending
    #: one stays until an administrator acts on it.
    access_request_retention_days: int
    #: The longest window a rate limit counts an address or account over. The
    #: counters are memory only: an idle one is dropped when next touched or
    #: crowded out, and all of them with a restart — not on a timer, which is
    #: why the notice states the window and the restart, not a deletion time.
    rate_limit_window_s: int


class PrivacyNotice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operator: PrivacyOperator
    #: False on a ``disabled`` deployment: no accounts, no sign-in, nothing
    #: below about accounts applies.
    accounts: bool
    access_requests: bool
    #: Sign-in providers a person can choose. Only fully configured ones.
    oauth_providers: list[str]
    #: ``smtp``: invitations go through the operator's mail relay. ``manual``:
    #: an administrator passes the link on themselves. Null without accounts.
    mail_delivery: Literal["manual", "smtp"] | None
    retention: PrivacyRetention | None
    #: Where place searches are sent (the host only).
    geocoder: str


@router.get("", response_model=PrivacyNotice)
def privacy_notice(request: Request) -> PrivacyNotice:
    deployment = get_deployment(request)
    privacy = deployment.privacy if deployment is not None else PrivacySettings()
    geocoding = deployment.geocoding if deployment is not None else GeocodingSettings()
    runtime = get_auth_runtime(request)
    retention = None
    mail_delivery: Literal["manual", "smtp"] | None = None
    if runtime is not None:
        auth = runtime.settings
        retention = PrivacyRetention(
            session_idle_ttl_s=auth.session_idle_ttl_s,
            session_absolute_ttl_s=auth.session_absolute_ttl_s,
            admin_session_idle_ttl_s=auth.admin_session_idle_ttl_s,
            admin_session_absolute_ttl_s=auth.admin_session_absolute_ttl_s,
            expired_session_sweep_s=SESSION_SWEEP_INTERVAL_S,
            invite_ttl_s=auth.invite_ttl_s,
            invite_retention_days=auth.invite_retention_days,
            access_request_retention_days=auth.access_request_retention_days,
            # The request-count limiters run on hour windows (`build_auth_runtime`);
            # the login backoff on its own, configurable one.
            rate_limit_window_s=max(3600, auth.login_rate_limit_window_s),
        )
        mail_delivery = (
            "manual"
            if isinstance(runtime.invitations, ManualInvitationDelivery)
            else "smtp"
        )
    return PrivacyNotice(
        operator=PrivacyOperator.model_validate(privacy.model_dump()),
        accounts=runtime is not None,
        access_requests=runtime is not None
        and runtime.settings.access_requests_enabled,
        oauth_providers=(
            runtime.oauth.configured_providers()
            if runtime is not None and runtime.oauth is not None
            else []
        ),
        mail_delivery=mail_delivery,
        retention=retention,
        geocoder=urlsplit(geocoding.endpoint).hostname or geocoding.endpoint,
    )


__all__ = ["router"]
