"""Tier 3 — ScenarioRepository.create_scenario uniqueness invariant.

Parametrized over the registered storage backends. Covers the ``(project_id, name)``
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
from tests._support.backends import open_backend, open_project


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


@pytest.mark.contract
def test_create_scenario_rejects_duplicate_name_in_project(
    project_backend: Any,
) -> None:
    pid = project_backend.contract_project_id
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
    # Two registered projects, not two bare ids: under a shared schema
    # scenario.project_id is a foreign key, so "a different project" has to be
    # one that exists.
    a = project_backend.scenario.create_scenario(
        project_id=project_backend.contract_project_id,
        name="baseline",
        config_snapshot_id=snap,
    )
    b = project_backend.scenario.create_scenario(
        project_id=project_backend.contract_register_project(ProjectId(uuid4())),
        name="baseline",
        config_snapshot_id=snap,
    )
    assert a != b
