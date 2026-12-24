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


@pytest.mark.unit
@pytest.mark.parametrize(
    ("payload", "match"),
    [
        ({"storage": {"pool": {"min_size": 12, "max_size": 4}}}, "min_size"),
        (
            {
                "server": {
                    "db_max_pending_requests": 4,
                    "db_max_concurrent_execution": 8,
                }
            },
            "db_max_concurrent_execution",
        ),
        (
            {
                "auth": {
                    "session_idle_ttl_s": 1000,
                    "session_absolute_ttl_s": 500,
                }
            },
            "session_idle_ttl_s",
        ),
        (
            {
                "auth": {
                    "admin_session_idle_ttl_s": 1000,
                    "admin_session_absolute_ttl_s": 500,
                }
            },
            "admin_session_idle_ttl_s",
        ),
        ({"server": {"body_size_limit_mb": 0}}, "body_size_limit_mb"),
        ({"mail": {"port": 70000}}, "port"),
        ({"auth": {"argon2_max_concurrency": 0}}, "argon2_max_concurrency"),
    ],
)
def test_deployment_cross_field_and_bound_validators(
    payload: dict[str, object], match: str
) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match=match):
        DeploymentConfig.model_validate(payload)


@pytest.mark.unit
def test_empty_env_strings_coerce_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GHSCI_STORAGE__UPLOADS_DIR", "")
    monkeypatch.setenv("GHSCI_AUTH__PUBLIC_BASE_URL", "")
    monkeypatch.setenv("GHSCI_REPORTING__FONTS_DIR", "")
    cfg = DeploymentConfig()
    assert cfg.storage.uploads_dir is None
    assert cfg.auth.public_base_url is None
    assert cfg.reporting.fonts_dir is None


@pytest.mark.unit
def test_server_edition_validator_does_not_mutate_input_dict() -> None:
    raw: dict[str, object] = {"edition": "server", "storage": {}}
    cfg = DeploymentConfig.model_validate(raw)
    assert cfg.storage.backend == "postgres"
    assert raw == {"edition": "server", "storage": {}}


@pytest.mark.unit
def test_dataset_metadata_is_frozen() -> None:
    from pydantic import ValidationError

    from ghsci.settings.metadata import OSM_DATASET_METADATA

    with pytest.raises(ValidationError):
        OSM_DATASET_METADATA.title = "mutated"  # type: ignore[misc]
