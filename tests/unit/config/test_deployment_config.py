"""Tier 2 — ``DeploymentConfig`` defaults + env-var override."""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.settings.deployment import StorageSettings


@pytest.mark.unit
def test_defaults_are_self_consistent() -> None:
    cfg = DeploymentConfig()
    assert cfg.storage.backend == "duckdb"
    assert cfg.lineage.transport == "file"
    assert cfg.executor.worker_memory_limit_bytes == 24 * 1024**3
    assert cfg.executor.worker_scratch_limit_bytes == 40 * 1024**3


@pytest.mark.unit
def test_env_vars_override_via_nested_delimiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GHSCI_SERVER__ENABLE_DOCS", "false")
    monkeypatch.setenv("GHSCI_LINEAGE__TRANSPORT", "http")
    cfg = DeploymentConfig()
    assert cfg.server.enable_docs is False
    assert cfg.lineage.transport == "http"


@pytest.mark.unit
def test_executor_resource_and_rollout_env_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GHSCI_EXECUTOR__WORKER_MEMORY_LIMIT_BYTES", "0")
    monkeypatch.setenv(
        "GHSCI_EXECUTOR__NETWORK_BACKEND_ROLLOUT_MODE", "legacy_osmnx_xml"
    )
    monkeypatch.setenv("GHSCI_EXECUTOR__LEGACY_FOLD_ENGINE", "auto")
    cfg = DeploymentConfig()
    assert cfg.executor.worker_memory_limit_bytes == 0
    assert cfg.executor.network_backend_rollout_mode == "legacy_osmnx_xml"
    assert cfg.executor.legacy_fold_engine == "auto"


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


@pytest.mark.unit
def test_data_dir_derives_db_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    # Default layout is unchanged.
    s = StorageSettings()
    assert s.global_db_path == Path("data/global.duckdb")
    assert s.project_db_dir == Path("data/projects")

    # Setting only data_dir relocates the whole storage tree.
    monkeypatch.setenv("GHSCI_STORAGE__DATA_DIR", "/var/lib/ghsci")
    cfg = DeploymentConfig()
    assert cfg.storage.global_db_path == Path("/var/lib/ghsci/global.duckdb")
    assert cfg.storage.project_db_dir == Path("/var/lib/ghsci/projects")


@pytest.mark.unit
def test_explicit_db_path_overrides_data_dir_derivation() -> None:
    s = StorageSettings(data_dir=Path("/foo"), global_db_path=Path("/bar/g.duckdb"))
    assert s.global_db_path == Path("/bar/g.duckdb")  # explicit wins
    assert s.project_db_dir == Path("/foo/projects")  # still derived from data_dir
