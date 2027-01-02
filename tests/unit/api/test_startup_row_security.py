"""The startup check that tells an operator PostgreSQL row security is not in force."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from ghsci.api.startup_checks import (
    validate_deployment,
    warn_if_row_security_is_inert,
)
from ghsci.auth.activation import ActivationStateError
from ghsci.settings.deployment import DeploymentConfig


def _deployment(**changes: Any) -> DeploymentConfig:
    storage = {"backend": "postgres", "dsn": "postgresql://owner@db/ghsci"}
    auth = {"mode": "enforced"}
    storage.update(changes.get("storage", {}))
    auth.update(changes.get("auth", {}))
    return DeploymentConfig.model_validate({"storage": storage, "auth": auth})


def test_the_owner_login_with_sign_in_is_reported_and_startup_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        warn_if_row_security_is_inert(_deployment())  # returns: no refusal

    (record,) = caplog.records
    assert record.levelno == logging.ERROR
    text = record.getMessage()
    assert "GHSCI_STORAGE__RUNTIME_ROLE" in text
    assert "row security" in text
    assert "owner" in text and "application" in text
    assert "POSTGRES_RUNTIME_ROLES.md" in text
    assert "owner@db" not in text  # the connection string is a secret


@pytest.mark.parametrize(
    "changes",
    [
        {"storage": {"backend": "duckdb", "dsn": None}},
        {"auth": {"mode": "disabled"}},
        {"storage": {"runtime_role": "application", "migrate_on_start": False}},
        {"storage": {"runtime_role": "maintenance", "migrate_on_start": False}},
        # Requests then use the restricted login, whatever the role says.
        {"storage": {"app_dsn": "postgresql://app@db/ghsci"}},
    ],
    ids=["duckdb", "no-sign-in", "application", "maintenance", "app-login"],
)
def test_any_other_deployment_logs_nothing(
    changes: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        warn_if_row_security_is_inert(_deployment(**changes))

    assert caplog.records == []


def test_the_production_startup_check_runs_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    deployment = _deployment(storage={"allow_unrestricted_uploads": True})
    deployment = deployment.model_copy(
        update={
            "server": deployment.server.model_copy(update={"serve_frontend": False})
        }
    )
    with caplog.at_level(logging.ERROR, logger="ghsci.api.startup"):
        # This bare deployment lacks other settings and is refused further on:
        # not the point here.
        with pytest.raises((ValueError, ActivationStateError)):
            validate_deployment(deployment)

    assert [r.name for r in caplog.records] == ["ghsci.api.startup"]
