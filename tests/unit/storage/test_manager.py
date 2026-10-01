"""Tier 2 — StorageManager builds the DuckDB backend.

DuckDB is the single v1 persistence implementation (see
``docs/adr/0001-eliminate-in-memory-storage-adapter.md``); the manager no longer
selects between backends.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.settings import DeploymentConfig, RegionFromBounds
from ghsci.storage.duckdb.backend import DuckdbProjectBackend
from ghsci.storage.ids import ProjectId
from ghsci.storage.manager import StorageManager
from ghsci.testing import make_population_source, make_project_config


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
                # Run control, not a port: lets a cancel stop the statement in
                # flight instead of waiting for it.
                "interrupt_running_statements",
                # Lifecycle, not a port: releases the connection and the
                # ownership lease together, in that order.
                "close",
            }
        }
        assert actual == expected
    finally:
        global_backend.close()


@pytest.mark.unit
def test_reset_project_preserves_run_diagnostics_but_delete_project_does_not(
    tmp_path: Path,
) -> None:
    """Reset is the recovery action for the very failures those logs explain, so
    wiping them would destroy the evidence that justified it — and the incident
    rows that survive a reset point at these files by URI.

    Delete is the opposite case: the project is gone, its incidents go with it,
    and there is nothing left for the logs to explain.
    """
    manager = _manager(tmp_path)
    global_backend = manager.open_global_backend()
    try:
        project_id = ProjectId(uuid4())
        artifacts = tmp_path / "artifacts" / str(project_id)
        diagnostics = artifacts / "runs" / "some-run" / "diagnostics"
        diagnostics.mkdir(parents=True)
        (diagnostics / "worker.log").write_text("crash evidence")
        loader_artifact = artifacts / "network"
        loader_artifact.mkdir(parents=True)
        (loader_artifact / "graph.pkl").write_text("derived")

        config = make_project_config(
            name="reset diagnostics",
            codename="reset-diag",
            region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
            population=make_population_source(
                preset="ghs_pop_2023a", params={"year": 2020}
            ),
        )
        global_backend.project_config.save_intent(project_id, config)
        global_backend.reset_project(project_id)

        assert (diagnostics / "worker.log").read_text() == "crash evidence"
        # Loader artifacts ARE derived data and must still go.
        assert not loader_artifact.exists()

        global_backend.delete_project(project_id)
        assert not artifacts.exists()
    finally:
        global_backend.close()
