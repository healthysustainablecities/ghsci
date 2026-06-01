"""Tier 2 — ``DeploymentConfig`` defaults + env-var override."""

from __future__ import annotations

import pytest

from ghsci.settings import DeploymentConfig


@pytest.mark.unit
def test_defaults_are_self_consistent() -> None:
    cfg = DeploymentConfig()
    assert cfg.storage.backend == "duckdb"
    assert cfg.lineage.emit_per_task is False  # off by default in v1
    assert cfg.executor.apply_concurrency_per_project == 1
    assert cfg.cache.idempotency_ttl_s == 86_400


@pytest.mark.unit
def test_env_vars_override_via_nested_delimiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GHSCI_SERVER__PORT", "9001")
    monkeypatch.setenv("GHSCI_LINEAGE__EMIT_PER_TASK", "true")
    cfg = DeploymentConfig()
    assert cfg.server.port == 9001
    assert cfg.lineage.emit_per_task is True


@pytest.mark.unit
def test_geocoding_defaults() -> None:
    geo = DeploymentConfig().geocoding
    assert geo.provider == "nominatim"
    assert geo.endpoint == "https://nominatim.openstreetmap.org"
    assert geo.user_agent.startswith("ghsci")  # descriptive, non-empty
    assert geo.min_interval_s == 1.0  # ToS ≤1 req/s
    assert geo.max_retries == 3


@pytest.mark.unit
def test_geocoding_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GHSCI_GEOCODING__ENDPOINT", "http://localhost:8080")
    monkeypatch.setenv("GHSCI_GEOCODING__USER_AGENT", "my-app/9 (+me@example.org)")
    monkeypatch.setenv("GHSCI_GEOCODING__MIN_INTERVAL_S", "0")
    cfg = DeploymentConfig()
    assert cfg.geocoding.endpoint == "http://localhost:8080"
    assert cfg.geocoding.user_agent == "my-app/9 (+me@example.org)"
    assert cfg.geocoding.min_interval_s == 0.0


@pytest.mark.unit
def test_geocoding_empty_user_agent_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import ValidationError

    monkeypatch.setenv("GHSCI_GEOCODING__USER_AGENT", "   ")
    with pytest.raises(ValidationError, match="user_agent"):
        DeploymentConfig()
