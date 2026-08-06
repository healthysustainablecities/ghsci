"""Tier 3 — ``ProjectLayersManifestRepository`` contract (both backends).

The materialized manifest store lets ``GET …/layers`` serve from the global DB
without opening the locked per-project DB. Parameterized over the control-plane
backends (``duckdb``, ``sqlite``) per
``docs/adr/0003-server-owned-project-workflow.md`` §6.3.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.ids import ProjectId
from tests._support.control_plane import CONTROL_PLANE_BACKENDS, control_plane


@pytest.fixture(params=CONTROL_PLANE_BACKENDS)
def backend(request: Any, tmp_path: Any) -> Iterator[Any]:
    with control_plane(request.param, tmp_path) as b:
        yield b


def _manifest(version: str) -> dict[str, Any]:
    """A representative materialized manifest blob (nested layers + choropleth)."""
    return {
        "project_id": "p",
        "scenario_id": None,
        "version": version,
        "has_data": True,
        "layers": [
            {
                "type_slug": "grid_cell",
                "name": "Population",
                "count": 42,
                "choropleth_attribute": "population_total",
            }
        ],
        "pipeline_running": False,
        "compute_running": False,
        "data_state": "current",
        "last_run": None,
    }


def _project(backend: Any) -> ProjectId:
    """Create a real project row and return its id.

    A manifest belongs to a project, and on the SQLite control plane that is a
    declared foreign key (ADR 0003 D2) rather than a naming convention. These
    tests used to write manifests for project ids that were never created,
    which the FK-less DuckDB table accepted; inserting the parent is both what
    production does and what keeps the contract backend-neutral.
    """
    pid = ProjectId(uuid4())
    backend.project_config.save_draft(
        pid,
        name="Manifest Host",
        codename="manifest-host",
        config={},
        create_if_absent=True,
    )
    return pid


@pytest.mark.contract
def test_get_none_when_no_manifest(backend: Any) -> None:
    assert backend.project_layers_manifest.get(ProjectId(uuid4())) is None


@pytest.mark.contract
def test_put_then_get_roundtrips(backend: Any) -> None:
    pid = _project(backend)
    blob = _manifest("h1")
    backend.project_layers_manifest.put(
        project_id=pid, version="h1", manifest_json=blob
    )
    got = backend.project_layers_manifest.get(pid)
    assert got is not None
    assert got == blob
    # Deep structure (nested layers) survives the round trip.
    assert got["layers"][0]["choropleth_attribute"] == "population_total"


@pytest.mark.contract
def test_put_same_version_upserts(backend: Any) -> None:
    """Re-applying the same config re-puts the same version — last write wins."""
    pid = _project(backend)
    backend.project_layers_manifest.put(
        project_id=pid, version="h1", manifest_json=_manifest("h1")
    )
    updated = _manifest("h1")
    updated["layers"][0]["count"] = 99
    backend.project_layers_manifest.put(
        project_id=pid, version="h1", manifest_json=updated
    )
    got = backend.project_layers_manifest.get(pid)
    assert got is not None
    assert got["layers"][0]["count"] == 99


@pytest.mark.contract
def test_get_is_isolated_from_caller_mutation(backend: Any) -> None:
    """A returned manifest is a copy — mutating it must not corrupt the store."""
    pid = _project(backend)
    backend.project_layers_manifest.put(
        project_id=pid, version="h1", manifest_json=_manifest("h1")
    )
    got = backend.project_layers_manifest.get(pid)
    assert got is not None
    got["layers"].append({"type_slug": "evil"})
    again = backend.project_layers_manifest.get(pid)
    assert again is not None
    assert [layer["type_slug"] for layer in again["layers"]] == ["grid_cell"]


@pytest.mark.contract
def test_manifest_scoped_per_project(backend: Any) -> None:
    pid_a, pid_b = _project(backend), ProjectId(uuid4())
    backend.project_layers_manifest.put(
        project_id=pid_a, version="h1", manifest_json=_manifest("h1")
    )
    assert backend.project_layers_manifest.get(pid_b) is None
    assert backend.project_layers_manifest.get(pid_a) is not None
