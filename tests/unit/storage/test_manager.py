"""Tier 2 — StorageManager hands out an in-memory backend in v1."""

from __future__ import annotations

import pytest

from ghsci.storage.manager import StorageManager
from ghsci.storage.memory import MemoryBackend


@pytest.mark.unit
def test_default_backend_kind_matches_settings() -> None:
    manager = StorageManager()
    assert manager.backend_kind == "duckdb"


@pytest.mark.unit
def test_open_global_backend_is_singleton() -> None:
    manager = StorageManager(backend_kind="memory")
    a = manager.open_global_backend()
    b = manager.open_global_backend()
    assert a is b
    assert isinstance(a, MemoryBackend)


@pytest.mark.unit
def test_open_project_backend_returns_project_scoped_handle() -> None:
    from uuid import uuid4

    from ghsci.storage.ids import ProjectId

    manager = StorageManager(backend_kind="memory")
    project_id = ProjectId(uuid4())
    backend = manager.open_project_backend(project_id)
    assert backend.project_id == project_id


@pytest.mark.unit
def test_open_project_backend_exposes_per_project_ports() -> None:
    """The 15 per-project ports must all be reachable on the project handle."""
    from uuid import uuid4

    from ghsci.storage.ids import ProjectId
    from ghsci.storage.memory import MemoryProjectBackend

    manager = StorageManager(backend_kind="memory")
    backend = manager.open_project_backend(ProjectId(uuid4()))
    expected = set(MemoryProjectBackend.port_names())
    actual = {
        name
        for name in dir(backend)
        if not name.startswith("_")
        and name
        not in {
            "port_names",
            "project_id",
            "apply_curated_write_batch",
            "unit_of_work",
        }
    }
    assert actual == expected
