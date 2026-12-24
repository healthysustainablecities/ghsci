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
    "auth.totp_encryption_keys": "v1:totp-key-sentinel-0123456789abcdef",
    "auth.google_client_secret": "google-secret-sentinel",
    "auth.github_client_secret": "github-secret-sentinel",
    "storage.dsn": "postgresql://ghsci:dsn-password-sentinel@db.example/ghsci",
    "storage.maintenance_dsn": "postgresql://ghsci_maint:maint-secret-sentinel@db.example/ghsci",
}


def _configured() -> DeploymentConfig:
    # mail.password is also plain SecretStr (tested separately below because
    # mail.mode="manual" rejects a password by design).
    return DeploymentConfig.model_validate(
        {
            "auth": {
                "secret_key": _SENTINELS["auth.secret_key"],
                "totp_encryption_keys": _SENTINELS["auth.totp_encryption_keys"],
                "google_client_id": "google-id",
                "google_client_secret": _SENTINELS["auth.google_client_secret"],
                "github_client_id": "github-id",
                "github_client_secret": _SENTINELS["auth.github_client_secret"],
            },
            "storage": {
                "dsn": _SENTINELS["storage.dsn"],
                "maintenance_dsn": _SENTINELS["storage.maintenance_dsn"],
            },
        }
    )


def test_no_secret_value_survives_a_dump_surface() -> None:
    """``model_dump_json()`` without the transport context is a logging surface
    too, and masks exactly like repr."""
    deployment = _configured()
    for surface in (
        repr(deployment),
        str(deployment),
        repr(deployment.model_dump()),
        deployment.model_dump_json(),
    ):
        for name, value in _SENTINELS.items():
            assert value not in surface, f"{name} leaked via a dump surface"


def test_env_loading_coerces_to_secret_types(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `GHSCI_*` env path — how production actually sets these — must land
    on the secret types too, not only explicit model construction."""
    monkeypatch.setenv("GHSCI_AUTH__SECRET_KEY", _SENTINELS["auth.secret_key"])
    monkeypatch.setenv(
        "GHSCI_AUTH__TOTP_ENCRYPTION_KEYS", _SENTINELS["auth.totp_encryption_keys"]
    )
    monkeypatch.setenv("GHSCI_STORAGE__DSN", _SENTINELS["storage.dsn"])

    deployment = DeploymentConfig()

    assert isinstance(deployment.auth.secret_key, SecretStr)
    assert isinstance(deployment.auth.totp_encryption_keys, SecretStr)
    assert isinstance(deployment.storage.dsn, SecretStr)
    assert _SENTINELS["storage.dsn"] not in repr(deployment)
    assert _SENTINELS["auth.totp_encryption_keys"] not in repr(deployment)


def test_worker_transport_reveals_only_worker_secrets() -> None:
    """The subprocess worker is handed the deployment as JSON
    (`WorkerJob.deployment_json`) and re-validates it. Worker-needed secrets
    (like `storage.dsn`) must round-trip under `reveal_secrets=True`, whereas
    API-only secrets (`auth.*`, `mail.password`) must stay masked even there.
    """
    original = _configured()
    wire = original.model_dump_json(context={"reveal_secrets": True})

    rehydrated = DeploymentConfig.model_validate_json(wire)

    assert rehydrated.storage.dsn is not None
    assert rehydrated.storage.dsn.get_secret_value() == _SENTINELS["storage.dsn"]
    assert isinstance(rehydrated.storage.dsn, SecretStr)
    assert _SENTINELS["storage.dsn"] not in repr(rehydrated)

    # API-only / maintenance secrets never leave the API process in plaintext,
    # even on the opt-in worker transport.
    for key in (
        "auth.secret_key",
        "auth.totp_encryption_keys",
        "auth.google_client_secret",
        "auth.github_client_secret",
        "storage.maintenance_dsn",
    ):
        assert _SENTINELS[key] not in wire, (
            f"API-only secret {key} leaked into worker wire"
        )

    smtp = DeploymentConfig.model_validate(
        {
            "mail": {
                "mode": "smtp",
                "transport": "starttls",
                "host": "smtp.example.org",
                "port": 587,
                "username": "mailer",
                "password": "smtp-password-sentinel",
                "from_address": "noreply@example.org",
            }
        }
    )
    assert "smtp-password-sentinel" not in smtp.model_dump_json(
        context={"reveal_secrets": True}
    )


def test_python_mode_dump_keeps_the_secret_objects() -> None:
    """`model_dump()` (python mode) must return the SecretStr OBJECTS, not
    masked strings: callers re-validate that dump into a new DeploymentConfig
    (the admin test fixture does), and a masked string there fails the boot
    check exactly like the worker-transport bug did. `when_used="json"` pins
    the serializer to JSON surfaces only.
    """
    dumped = _configured().model_dump()
    assert isinstance(dumped["storage"]["dsn"], SecretStr)
    assert dumped["storage"]["dsn"].get_secret_value() == _SENTINELS["storage.dsn"]
    rebuilt = DeploymentConfig.model_validate(dumped)
    assert rebuilt.storage.dsn is not None
    assert rebuilt.storage.dsn.get_secret_value() == _SENTINELS["storage.dsn"]
