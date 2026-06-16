"""Tier 3 — ``ProjectLayersManifestRepository`` contract (both backends).

The materialized Explore-map manifest store (migration ``0004``) lets
``GET …/layers`` serve from the global DB without opening the locked
per-project DB. Parameterized over ``[memory, duckdb]`` per the M2 rule.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.ids import ProjectId


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def backend(request: pytest.FixtureRequest, tmp_path: Any) -> Any:
    kind: str = request.param
    if kind == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend()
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
        b = DuckdbBackend(deployment)
        try:
            yield b
        finally:
            b.close()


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
                "choropleth": {"attribute": "population_total", "breaks": [1.0, 2.5]},
            }
        ],
        "pipeline_running": False,
        "compute_running": False,
        "data_state": "fresh",
        "last_run": None,
    }


@pytest.mark.contract
def test_get_none_when_no_manifest(backend: Any) -> None:
    assert backend.project_layers_manifest.get(ProjectId(uuid4())) is None


@pytest.mark.contract
def test_put_then_get_roundtrips(backend: Any) -> None:
    pid = ProjectId(uuid4())
    blob = _manifest("h1")
    backend.project_layers_manifest.put(
        project_id=pid, version="h1", manifest_json=blob
    )
    got = backend.project_layers_manifest.get(pid)
    assert got is not None
    assert got == blob
    # Deep structure (nested layers + choropleth) survives the round trip.
    assert got["layers"][0]["choropleth"]["breaks"] == [1.0, 2.5]


@pytest.mark.contract
def test_put_same_version_upserts(backend: Any) -> None:
    """Re-applying the same config re-puts the same version — last write wins."""
    pid = ProjectId(uuid4())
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
    pid = ProjectId(uuid4())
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
    pid_a, pid_b = ProjectId(uuid4()), ProjectId(uuid4())
    backend.project_layers_manifest.put(
        project_id=pid_a, version="h1", manifest_json=_manifest("h1")
    )
    assert backend.project_layers_manifest.get(pid_b) is None
    assert backend.project_layers_manifest.get(pid_a) is not None
