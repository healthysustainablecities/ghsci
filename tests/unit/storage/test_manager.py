"""Tier 2 — StorageManager builds the DuckDB backend.

DuckDB is the single v1 persistence implementation (see
``docs/adr/0001-eliminate-in-memory-storage-adapter.md``); the manager no longer
selects between backends.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb.backend import DuckdbProjectBackend
from ghsci.storage.ids import ProjectId
from ghsci.storage.manager import StorageManager


def _manager(tmp_path: Path) -> StorageManager:
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )
    return StorageManager(deployment=deployment)


@pytest.mark.unit
def test_default_backend_kind_is_duckdb() -> None:
    assert StorageManager().backend_kind == "duckdb"


@pytest.mark.unit
def test_open_global_backend_is_singleton(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    a = manager.open_global_backend()
    try:
        assert a is manager.open_global_backend()
    finally:
        a.close()


@pytest.mark.unit
def test_open_project_backend_returns_project_scoped_handle(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    global_backend = manager.open_global_backend()
    try:
        project_id = ProjectId(uuid4())
        backend = manager.open_project_backend(project_id)
        assert backend.project_id == project_id
    finally:
        global_backend.close()


@pytest.mark.unit
def test_open_project_backend_exposes_per_project_ports(tmp_path: Path) -> None:
    """The 15 per-project ports must all be reachable on the project handle."""
    manager = _manager(tmp_path)
    global_backend = manager.open_global_backend()
    try:
        backend = manager.open_project_backend(ProjectId(uuid4()))
        expected = set(DuckdbProjectBackend.port_names())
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
                # Connection-health property, not a repository port: it answers
                # "did a DuckDB fatal invalidate this database?" without
                # touching it. Excluded here so the port inventory keeps
                # meaning "the repository surface" rather than "every public
                # attribute".
                "is_database_invalidated",
            }
        }
        assert actual == expected
    finally:
        global_backend.close()
