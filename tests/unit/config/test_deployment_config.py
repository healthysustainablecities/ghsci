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
