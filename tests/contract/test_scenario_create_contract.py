"""Tier 3 — ScenarioRepository.create_scenario uniqueness invariant.

Parametrized over ``[memory, duckdb]``. Covers the ``(project_id, name)``
uniqueness the DuckDB adapter enforces via the ``ux_scenario_project_name``
UNIQUE index: a duplicate-name create raises a typed ``PreconditionFailedError``
(409) on BOTH backends rather than a raw UNIQUE ``ConstraintException`` (500).
Regression for the P0 "constraint → 500" fix (front-loaded, mirroring
``codename_conflict``).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.errors import PreconditionFailedError
from ghsci.storage.ids import ConfigSnapshotId, ProjectId


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Any]:
    kind: str = request.param
    if kind == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(ProjectId(uuid4()))
    else:
        from ghsci.settings import DeploymentConfig
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        backend = DuckdbBackend(deployment)
        try:
            yield backend.open_project_backend(ProjectId(uuid4()))
        finally:
            backend.close()


@pytest.mark.contract
def test_create_scenario_rejects_duplicate_name_in_project(
    project_backend: Any,
) -> None:
    pid = ProjectId(uuid4())
    snap = ConfigSnapshotId(uuid4())
    first = project_backend.scenario.create_scenario(
        project_id=pid, name="baseline", config_snapshot_id=snap
    )
    with pytest.raises(PreconditionFailedError):
        project_backend.scenario.create_scenario(
            project_id=pid, name="baseline", config_snapshot_id=snap
        )
    # A different name in the same project is still allowed.
    other = project_backend.scenario.create_scenario(
        project_id=pid, name="variant", config_snapshot_id=snap
    )
    assert other != first


@pytest.mark.contract
def test_create_scenario_name_unique_per_project_not_global(
    project_backend: Any,
) -> None:
    """Uniqueness is scoped by project_id: the same name in a different project
    is allowed."""
    snap = ConfigSnapshotId(uuid4())
    a = project_backend.scenario.create_scenario(
        project_id=ProjectId(uuid4()), name="baseline", config_snapshot_id=snap
    )
    b = project_backend.scenario.create_scenario(
        project_id=ProjectId(uuid4()), name="baseline", config_snapshot_id=snap
    )
    assert a != b
