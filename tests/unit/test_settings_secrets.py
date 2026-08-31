"""Secrets in `DeploymentConfig` are secret *types*, not disciplined strings.

The failure this pins: a startup diagnostic, a crash report, or an incident
record does `repr(deployment)` (or logs a sub-model), and the session HMAC key,
an OAuth client secret, or the Postgres password rides out with it. With
`SecretStr` the repr masks itself, so "never logged" is a property of the type
rather than a promise every future log line must remember to keep.
"""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from ghsci.settings.deployment import DeploymentConfig

pytestmark = pytest.mark.unit

_SENTINELS = {
    "auth.secret_key": "hmac-key-sentinel-0123456789abcdef-0123456789abcdef",
    "auth.google_client_secret": "google-secret-sentinel",
    "auth.github_client_secret": "github-secret-sentinel",
    "storage.dsn": "postgresql://ghsci:dsn-password-sentinel@db.example/ghsci",
}


def _configured() -> DeploymentConfig:
    # mail.password (the pre-existing SecretStr) is deliberately absent:
    # mail.mode="manual" rejects a password by design, and this test pins the
    # four fields this change converted, not the one that was already secret.
    return DeploymentConfig.model_validate(
        {
            "auth": {
                "secret_key": _SENTINELS["auth.secret_key"],
                "google_client_id": "google-id",
                "google_client_secret": _SENTINELS["auth.google_client_secret"],
                "github_client_id": "github-id",
                "github_client_secret": _SENTINELS["auth.github_client_secret"],
            },
            "storage": {"dsn": _SENTINELS["storage.dsn"]},
        }
    )


def test_no_secret_value_survives_repr_or_str() -> None:
    deployment = _configured()
    for surface in (repr(deployment), str(deployment), repr(deployment.model_dump())):
        for name, value in _SENTINELS.items():
            assert value not in surface, f"{name} leaked via a dump surface"


def test_the_values_are_still_reachable_on_purpose() -> None:
    """`get_secret_value()` is the single, deliberate way out — the consumers
    (SessionService, OAuthService, open_postgres_backend, the SMTP client)
    all unwrap at their own boundary."""
    deployment = _configured()

    assert deployment.auth.secret_key is not None
    assert (
        deployment.auth.secret_key.get_secret_value() == _SENTINELS["auth.secret_key"]
    )
    assert deployment.storage.dsn is not None
    assert deployment.storage.dsn.get_secret_value() == _SENTINELS["storage.dsn"]


def test_env_loading_coerces_to_secret_types(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `GHSCI_*` env path — how production actually sets these — must land
    on the secret types too, not only explicit model construction."""
    monkeypatch.setenv("GHSCI_AUTH__SECRET_KEY", _SENTINELS["auth.secret_key"])
    monkeypatch.setenv("GHSCI_STORAGE__DSN", _SENTINELS["storage.dsn"])

    deployment = DeploymentConfig()

    assert isinstance(deployment.auth.secret_key, SecretStr)
    assert isinstance(deployment.storage.dsn, SecretStr)
    assert _SENTINELS["storage.dsn"] not in repr(deployment)
