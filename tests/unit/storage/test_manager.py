"""Tier 2 — StorageManager hands out an in-memory backend in v1."""

from __future__ import annotations

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.storage.manager import StorageManager
from ghsci.storage.memory import MemoryBackend


@pytest.mark.unit
def test_default_backend_is_in_memory() -> None:
    manager = StorageManager()
    assert manager.backend_kind == "duckdb"  # config default
    backend = manager.open_backend()
    # M4 will swap this for DuckdbBackend; until then the manager hands
    # out the in-memory implementation so the API + tests stay green.
    assert isinstance(backend, MemoryBackend)


@pytest.mark.unit
def test_explicit_deployment_config_round_trips() -> None:
    deployment = DeploymentConfig()
    manager = StorageManager(deployment=deployment)
    assert manager.backend_kind == deployment.storage.backend
    assert isinstance(manager.open_backend(), MemoryBackend)
