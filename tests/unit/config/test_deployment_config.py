"""Tier 2 — ``DeploymentConfig`` defaults + env-var override."""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.settings.deployment import StorageSettings


@pytest.mark.unit
def test_env_vars_override_via_nested_delimiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, value in {
        "SERVER__ENABLE_DOCS": "false",
        "LINEAGE__TRANSPORT": "http",
        "EXECUTOR__WORKER_MEMORY_LIMIT_BYTES": "0",
        "EXECUTOR__NETWORK_BACKEND_ROLLOUT_MODE": "legacy_osmnx_xml",
        "EXECUTOR__LEGACY_FOLD_ENGINE": "auto",
        "GEOCODING__ENDPOINT": "http://localhost:8080",
        "GEOCODING__USER_AGENT": "my-app/9 (+me@example.org)",
        "GEOCODING__MIN_INTERVAL_S": "0",
    }.items():
        monkeypatch.setenv(f"GHSCI_{name}", value)
    cfg = DeploymentConfig()
    assert cfg.server.enable_docs is False
    assert cfg.lineage.transport == "http"
    # 0 is a value (no limit, no wait), not "unset"
    assert cfg.executor.worker_memory_limit_bytes == 0
    assert cfg.executor.network_backend_rollout_mode == "legacy_osmnx_xml"
    assert cfg.executor.legacy_fold_engine == "auto"
    assert cfg.geocoding.endpoint == "http://localhost:8080"
    assert cfg.geocoding.user_agent == "my-app/9 (+me@example.org)"
    assert cfg.geocoding.min_interval_s == 0.0


@pytest.mark.unit
def test_geocoding_defaults() -> None:
    geo = DeploymentConfig().geocoding
    assert geo.provider == "nominatim"
    assert geo.endpoint == "https://nominatim.openstreetmap.org"
    assert geo.user_agent.startswith("ghsci")  # descriptive, non-empty
    assert geo.min_interval_s == 1.0  # ToS ≤1 req/s
    assert geo.max_retries == 3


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
