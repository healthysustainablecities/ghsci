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


def test_json_dump_stays_masked_without_the_transport_context() -> None:
    """`model_dump_json()` with no context is a logging/inspection surface and
    must mask, exactly like repr."""
    dumped = _configured().model_dump_json()
    for name, value in _SENTINELS.items():
        assert value not in dumped, f"{name} leaked via model_dump_json()"


def test_worker_transport_round_trips_real_secrets() -> None:
    """The subprocess worker is handed the deployment as JSON
    (`WorkerJob.deployment_json`) and re-validates it. Without the opt-in
    reveal context, the masked `**********` DSN reached libpq verbatim and
    every Postgres worker apply died with `missing "=" after "**********"`.
    This pins the full producer->consumer round trip at the real call shape
    (`phase_thunks` dumps, `worker.main` validates).
    """
    original = _configured()
    wire = original.model_dump_json(context={"reveal_secrets": True})

    rehydrated = DeploymentConfig.model_validate_json(wire)

    assert rehydrated.storage.dsn is not None
    assert rehydrated.storage.dsn.get_secret_value() == _SENTINELS["storage.dsn"]
    assert rehydrated.auth.secret_key is not None
    assert (
        rehydrated.auth.secret_key.get_secret_value() == _SENTINELS["auth.secret_key"]
    )
    # The rehydrated config is a SecretStr again: the reveal is transport-only,
    # not a downgrade of the type on the far side.
    assert isinstance(rehydrated.storage.dsn, SecretStr)
    assert _SENTINELS["storage.dsn"] not in repr(rehydrated)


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
