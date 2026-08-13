"""Cross-setting auth deployment invariants fail before runtime construction."""

from __future__ import annotations

import pytest

from ghsci.auth.deployment_security import validate_auth_deployment
from ghsci.settings.deployment import AuthSettings, MailSettings

pytestmark = pytest.mark.unit


def _auth(**changes: object) -> AuthSettings:
    return AuthSettings.model_validate(
        {
            "mode": "bootstrap",
            "secret_key": "s" * 32,
            "totp_encryption_keys": "unused-by-this-pure-validator",
            **changes,
        }
    )


def _smtp(**changes: object) -> MailSettings:
    return MailSettings.model_validate(
        {
            "mode": "smtp",
            "transport": "starttls",
            "host": "smtp.example.org",
            # Explicit: smtp mode requires the port to be stated, so that a
            # `tls` deployment cannot inherit the starttls default and hang.
            "port": 587,
            "from_address": "noreply@example.org",
            **changes,
        }
    )


@pytest.mark.parametrize(
    "url",
    [
        "ftp://app.example.org",
        "https://user:password@app.example.org",
        "https://app.example.org/base",
        "https://app.example.org/?tenant=a",
        "https://app.example.org/#fragment",
    ],
)
def test_public_base_url_is_a_canonical_http_origin(url: str) -> None:
    with pytest.raises(ValueError, match="PUBLIC_BASE_URL"):
        validate_auth_deployment(_auth(public_base_url=url), MailSettings())


def test_remote_auth_requires_https_secure_host_cookie() -> None:
    with pytest.raises(ValueError, match="HTTPS outside localhost"):
        validate_auth_deployment(
            _auth(
                public_base_url="http://app.example.org",
                cookie_secure=False,
                cookie_name="ghsci_session",
            ),
            MailSettings(),
        )
    with pytest.raises(ValueError, match="cookie_secure"):
        validate_auth_deployment(
            _auth(
                public_base_url="https://app.example.org",
                cookie_secure=False,
                cookie_name="__Host-ghsci_session",
            ),
            MailSettings(),
        )
    with pytest.raises(ValueError, match="__Host-ghsci_session"):
        validate_auth_deployment(
            _auth(public_base_url="https://app.example.org"), MailSettings()
        )

    validate_auth_deployment(
        _auth(
            public_base_url="https://app.example.org",
            cookie_name="__Host-ghsci_session",
        ),
        MailSettings(),
    )


def test_plain_http_is_available_only_as_a_working_loopback_configuration() -> None:
    validate_auth_deployment(
        _auth(public_base_url="http://127.0.0.1:8000", cookie_secure=False),
        MailSettings(),
    )
    with pytest.raises(ValueError, match="browser will discard"):
        validate_auth_deployment(
            _auth(public_base_url="http://localhost:8000"), MailSettings()
        )


@pytest.mark.parametrize("provider", ["google", "github"])
def test_oauth_provider_configuration_is_all_or_nothing(provider: str) -> None:
    with pytest.raises(ValueError, match="both client id and client secret"):
        validate_auth_deployment(
            _auth(**{f"{provider}_client_id": "id"}), MailSettings()
        )


@pytest.mark.parametrize("value", ["", "   "])
def test_oauth_credentials_cannot_be_blank(value: str) -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        validate_auth_deployment(
            _auth(google_client_id=value, google_client_secret="secret"),
            MailSettings(),
        )


def test_oauth_and_smtp_both_require_a_canonical_public_origin() -> None:
    with pytest.raises(ValueError, match="PUBLIC_BASE_URL"):
        validate_auth_deployment(
            _auth(google_client_id="id", google_client_secret="secret"),
            MailSettings(),
        )
    with pytest.raises(ValueError, match="PUBLIC_BASE_URL"):
        validate_auth_deployment(_auth(), _smtp())


def test_smtp_invitation_links_are_https() -> None:
    with pytest.raises(ValueError, match="HTTPS public_base_url"):
        validate_auth_deployment(
            _auth(public_base_url="http://localhost:8000", cookie_secure=False),
            _smtp(),
        )
    validate_auth_deployment(
        _auth(
            public_base_url="https://app.example.org",
            cookie_name="__Host-ghsci_session",
        ),
        _smtp(),
    )


def test_plain_dev_mail_is_loopback_only() -> None:
    local_mail = _smtp(
        transport="plain_dev",
        host="localhost",
        allow_plain_dev=True,
    )
    validate_auth_deployment(
        _auth(public_base_url="http://localhost:8000", cookie_secure=False),
        local_mail,
    )

    with pytest.raises(ValueError, match="loopback"):
        validate_auth_deployment(
            _auth(public_base_url="http://localhost:8000", cookie_secure=False),
            local_mail.model_copy(update={"host": "mail.internal"}),
        )
    with pytest.raises(ValueError, match="HTTPS outside localhost"):
        validate_auth_deployment(
            _auth(
                public_base_url="http://app.example.org",
                cookie_secure=False,
                cookie_name="ghsci_session",
            ),
            local_mail,
        )


def test_disabled_auth_does_not_reject_dormant_transport_settings() -> None:
    validate_auth_deployment(
        AuthSettings(public_base_url="http://app.example.org"), _smtp()
    )


def test_catastrophic_mfa_window_cannot_be_weaker_than_the_admin_window() -> None:
    with pytest.raises(ValueError, match="catastrophic_recent_mfa_window_s"):
        _auth(recent_mfa_window_s=300, catastrophic_recent_mfa_window_s=600)

    settings = _auth(recent_mfa_window_s=3600, catastrophic_recent_mfa_window_s=600)
    assert settings.catastrophic_recent_mfa_window_s == 600
