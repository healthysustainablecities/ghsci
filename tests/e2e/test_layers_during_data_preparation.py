"""Tier 5 — ``GET …/layers`` keeps serving the previous build during a rebuild.

A data-preparation phase holds the per-project DB in a subprocess, so the route
cannot build a manifest while one is in flight. It used to answer ``layers: []``
for the phase's whole duration, which emptied the Analysis map for minutes at a
time.

The previous generation is still whole on disk — its tiles and files are only
replaced when the phase publishes a new version — and the MATERIALIZED manifest
is a global-DB read that never touches the locked project database. So it is
served, flagged ``pipeline_running``.

Why this is safe to show mid-replacement while the indicator catalog is not: the
manifest is keyed by BUILD VERSION, one coherent snapshot of one generation. The
catalog's computed flags are a per-slug frontier, and showing that mid-run mixes
two generations.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.api.layers_service import (
    LayerManifestEntry,
    LayersManifestResponse,
    manifest_schema_version,
)
from ghsci.api.map_generation import MapGeneration
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import (
    attach_workflow_plane,
    make_control_plane,
    open_running_data_preparation,
)

NOW = datetime.now(UTC)


@contextmanager
def _seeded(tmp_path: Path) -> Iterator[tuple[TestClient, DuckdbBackend, ProjectId]]:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            attach_workflow_plane(
                create_app(backend, control_plane=make_control_plane(tmp_path))
            )
        )
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        seed_project(client.app.state.control_plane.project_config, pid, cfg)  # type: ignore[attr-defined]
        yield client, backend, pid


def _publish_prior_build(
    client: TestClient, backend: DuckdbBackend, pid: ProjectId
) -> str:
    """A previously completed data preparation, published — i.e. the project has
    a current map generation. Returns its version token."""
    from ghsci.storage.interfaces.workflow import (
        PhaseOutputRow,
        PhaseRunRow,
        WorkflowRunRow,
    )

    plane = client.app.state.control_plane  # type: ignore[attr-defined]
    snapshot = plane.project_config.create_snapshot(
        pid, make_project_config(), source="api", code_version="t"
    )
    workflow = plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=str(pid),
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase="data_preparation",
            recompute_policy="if_changed",
            stop_after_phase=False,
            status="succeeded",
            config_snapshot_id=str(snapshot.id),
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="t",
            code_version="t",
            trace_context=None,
            created_at=NOW,
        )
    )
    phase = PhaseRunRow(
        id=str(uuid4()),
        workflow_run_id=workflow.id,
        phase_key="data_preparation",
        phase_version=1,
        position=100,
        status="succeeded",
        created_at=NOW,
    )
    plane.workflow.create_phases([phase])
    plane.phase_output.publish(
        PhaseOutputRow(
            id=str(uuid4()),
            project_id=str(pid),
            scenario_id=None,
            scenario_key="",
            phase_key="data_preparation",
            phase_version=1,
            generation=1,
            phase_run_id=phase.id,
            input_fingerprint="fp",
            created_at=NOW,
        ),
        invalidates=[],
        now=NOW,
    )
    return MapGeneration(
        config_hash=str(snapshot.config_hash),
        apply_run_id=UUID(phase.id),
        schema_version=manifest_schema_version(),
    ).version


def _materialized_blob(pid: ProjectId, version: str) -> dict[str, Any]:
    """What ``put`` stores in production — a full, schema-valid dump. The read
    path validates cached blobs against the current schema, so a minimal fixture
    would be silently rejected and the test would pass for the wrong reason."""
    return LayersManifestResponse(
        project_id=str(pid),
        version=version,
        has_data=True,
        layers=[
            LayerManifestEntry(
                id="population",
                type_slug="grid_cell",
                name="Population",
                theme="population",
                transport="geojson",
                count=42,
                render_as="fill",
                color="#6366f1",
                z_index=20,
                minzoom=0,
                cluster=False,
                default_visible=True,
                scenario_aware=False,
                choropleth_attribute="population_total",
                geojson_url=f"/api/v1/projects/{pid}/layers/grid_cell/geojson",
            )
        ],
    ).model_dump(mode="json")


@pytest.mark.e2e
def test_prior_generation_is_served_while_data_preparation_runs(
    tmp_path: Path,
) -> None:
    with _seeded(tmp_path) as (client, backend, pid):
        version = _publish_prior_build(client, backend, pid)
        backend.project_layers_manifest.put(
            project_id=pid,
            version=version,
            manifest_json=_materialized_blob(pid, version),
        )
        open_running_data_preparation(client.app.state.control_plane, pid)  # type: ignore[attr-defined]

        body = client.get(f"/api/v1/projects/{pid}/layers").json()

        # The map keeps its layers instead of emptying for the whole rebuild.
        assert [layer["type_slug"] for layer in body["layers"]] == ["grid_cell"]
        assert body["has_data"] is True
        assert body["version"] == version
        # …and is still honest about what is happening: a rebuild, not a compute.
        assert body["pipeline_running"] is True
        assert body["compute_running"] is False
        assert body["data_state"] == "running"


@pytest.mark.e2e
def test_first_ever_run_has_nothing_to_serve(tmp_path: Path) -> None:
    # No prior build → no cached manifest → the honest empty answer, unchanged.
    # This is the documented ceiling: a first run cannot show layers it has not
    # produced yet.
    with _seeded(tmp_path) as (client, _backend, pid):
        open_running_data_preparation(client.app.state.control_plane, pid)  # type: ignore[attr-defined]

        body = client.get(f"/api/v1/projects/{pid}/layers").json()

        assert body["layers"] == []
        assert body["has_data"] is False
        assert body["pipeline_running"] is True
        assert body["data_state"] == "running"


@pytest.mark.e2e
def test_a_stale_cached_manifest_is_not_served(tmp_path: Path) -> None:
    # The cache is keyed by build version precisely so a blob from a DIFFERENT
    # generation can never be presented as this one. Without the version check
    # the map would paint layers that no longer describe the project.
    with _seeded(tmp_path) as (client, backend, pid):
        version = _publish_prior_build(client, backend, pid)
        stale = version.replace(version[-1], "0" if version[-1] != "0" else "1")
        backend.project_layers_manifest.put(
            project_id=pid, version=stale, manifest_json=_materialized_blob(pid, stale)
        )
        open_running_data_preparation(client.app.state.control_plane, pid)  # type: ignore[attr-defined]

        body = client.get(f"/api/v1/projects/{pid}/layers").json()

        assert body["layers"] == []
        assert body["has_data"] is False


@pytest.mark.e2e
def test_layer_names_follow_the_request_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.settings.deployment import DeploymentConfig, I18nSettings

    monkeypatch.setattr(
        "ghsci.api.vocabulary._translations",
        lambda tag: {"layer.population": "Población"} if tag == "es" else {},
    )
    with _seeded(tmp_path) as (client, backend, pid):
        client.app.state.deployment = DeploymentConfig(  # type: ignore[attr-defined]
            i18n=I18nSettings(preview_languages=["es"])
        )
        version = _publish_prior_build(client, backend, pid)
        backend.project_layers_manifest.put(
            project_id=pid,
            version=version,
            manifest_json=_materialized_blob(pid, version),
        )
        open_running_data_preparation(client.app.state.control_plane, pid)  # type: ignore[attr-defined]

        spanish = client.get(
            f"/api/v1/projects/{pid}/layers", headers={"Accept-Language": "es"}
        )
        english = client.get(f"/api/v1/projects/{pid}/layers")
        cached = backend.project_layers_manifest.get(pid)

    assert [layer["name"] for layer in spanish.json()["layers"]] == ["Población"]
    assert spanish.headers["content-language"] == "es"
    assert [layer["name"] for layer in english.json()["layers"]] == ["Population"]
    # The materialized manifest is shared by every reader, so it stays English.
    assert cached is not None
    assert [layer["name"] for layer in cached["layers"]] == ["Population"]


@pytest.mark.e2e
def test_workspace_layers_follow_the_request_language(tmp_path: Path) -> None:
    """The Analysis page builds its layers from the workspace, not from ``/layers``."""
    from ghsci.api.layers_service import MaterializedLayersManifest
    from ghsci.settings.deployment import DeploymentConfig, I18nSettings

    with _seeded(tmp_path) as (client, backend, pid):
        client.app.state.deployment = DeploymentConfig(  # type: ignore[attr-defined]
            i18n=I18nSettings(preview_languages=["es"])
        )
        version = _publish_prior_build(client, backend, pid)
        blob = _materialized_blob(pid, version)
        blob["layers"][0]["unit_label"] = "people"
        backend.project_layers_manifest.put(
            project_id=pid,
            version=version,
            manifest_json=MaterializedLayersManifest.model_validate(blob).model_dump(
                mode="json"
            ),
        )
        open_running_data_preparation(client.app.state.control_plane, pid)  # type: ignore[attr-defined]

        url = f"/api/v1/projects/{pid}/workspace"
        spanish = client.get(url, headers={"Accept-Language": "es"})
        english = client.get(url)
        # The Spanish copy a browser holds is no answer to an English request.
        other = client.get(url, headers={"If-None-Match": spanish.headers["etag"]})

    def shown(response: Any) -> list[tuple[str, str]]:
        return [
            (layer["name"], layer["unit_label"])
            for layer in response.json()["prepared_layers"]["items"]
        ]

    assert shown(spanish) == [("Población", "personas")]
    assert spanish.headers["content-language"] == "es"
    assert "Accept-Language" in spanish.headers["vary"]
    assert shown(english) == [("Population", "people")]
    assert other.status_code == 200


@pytest.mark.e2e
def test_a_raster_written_after_the_cache_is_served_while_the_db_is_held(
    tmp_path: Path,
) -> None:
    """Rasters land under one generation: the cached manifest is not stale for
    it, and needs no project DB to show them, so a held DB never empties the map."""
    from ghsci.api.layers_service import MaterializedLayersManifest
    from ghsci.launch.run_launcher import resolve_paths
    from ghsci.orchestration.rasters import composite_raster_key, rasters_dir
    from ghsci.settings.deployment import DeploymentConfig

    key = composite_raster_key("ab" * 32, 1)
    with _seeded(tmp_path) as (client, backend, pid):
        client.app.state.deployment = DeploymentConfig(  # type: ignore[attr-defined]
            storage={"data_dir": str(tmp_path / "data")}
        )
        version = _publish_prior_build(client, backend, pid)
        blob = _materialized_blob(pid, version)
        blob["layers"][0] |= {"transport": "raster", "geojson_url": None}
        backend.project_layers_manifest.put(
            project_id=pid,
            version=version,
            manifest_json=MaterializedLayersManifest.model_validate(
                {**blob, "raster_keys": {"population": key}}
            ).model_dump(mode="json"),
        )
        raster = rasters_dir(resolve_paths(client, pid).artifact_root) / f"{key}.tif"
        raster.parent.mkdir(parents=True)
        raster.write_bytes(b"")  # published after the manifest was cached
        open_running_data_preparation(client.app.state.control_plane, pid)  # type: ignore[attr-defined]

        body = client.get(f"/api/v1/projects/{pid}/layers").json()

        [layer] = body["layers"]
        assert layer["raster_url"] == f"/api/v1/projects/{pid}/rasters/{key}.json"
        assert "raster_keys" not in body
        raster.unlink()  # pruned
        [layer] = client.get(f"/api/v1/projects/{pid}/layers").json()["layers"]
        assert layer["raster_url"] is None


@pytest.mark.e2e
def test_a_composite_the_cache_does_not_know_rebuilds_it_once_the_db_is_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.api.layers_service import MaterializedLayersManifest
    from ghsci.launch.run_launcher import resolve_paths
    from ghsci.orchestration.rasters import composite_raster_key, rasters_dir
    from ghsci.settings.deployment import DeploymentConfig

    with _seeded(tmp_path) as (client, backend, pid):
        client.app.state.deployment = DeploymentConfig(  # type: ignore[attr-defined]
            storage={"data_dir": str(tmp_path / "data")}
        )
        version = _publish_prior_build(client, backend, pid)
        backend.project_layers_manifest.put(
            project_id=pid,
            version=version,
            manifest_json=MaterializedLayersManifest.model_validate(
                _materialized_blob(pid, version)
            ).model_dump(mode="json"),
        )
        composite = composite_raster_key("cd" * 32, 2)
        linked = rasters_dir(resolve_paths(client, pid).artifact_root)
        linked.mkdir(parents=True)
        (linked / f"{composite}.tif").write_bytes(b"")
        locked = True
        monkeypatch.setattr(
            "ghsci.api.routes.layers.project_db_locked", lambda *_: locked
        )

        def slugs() -> list[str]:
            body = client.get(f"/api/v1/projects/{pid}/layers").json()
            return [layer["type_slug"] for layer in body["layers"]]

        # held: the cached map stands; free: rebuilt from the (empty) project DB
        assert slugs() == ["grid_cell"]
        locked = False
        assert slugs() == []
        rebuilt = backend.project_layers_manifest.get(pid)
    assert rebuilt is not None and rebuilt["composites"] == [composite]
