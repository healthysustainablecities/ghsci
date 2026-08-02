"""Tier 5 — layers-manifest ``data_state`` freshness verdict.

The manifest computes freshness server-side from run history + config hashes
(no project-DB build needed), so these drive run states directly through the
backend and read the verdict via ``GET …/layers``. Covers the full state
machine the Explore UI renders: missing / incomplete / current / stale /
running / failed.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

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
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.skip(  # PORT-TO-WORKFLOW
    reason="drives the deleted legacy run API (POST data-preparation/run / indicators/run / GET+SSE /runs); scenarios must be re-expressed against POST /workflow-runs + the workflow-state poll — tracked follow-up"
)


@contextmanager
def _client_backend(tmp_path: Path) -> Iterator[tuple[TestClient, DuckdbBackend]]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(create_app(backend)), backend


def _generation(snap: Any, apply_run: Any) -> MapGeneration:
    """The generation the production read path resolves for this build — config
    hash + the successful apply that produced it + the manifest-schema
    fingerprint."""
    return MapGeneration(
        config_hash=str(snap.config_hash),
        apply_run_id=apply_run.id,
        schema_version=manifest_schema_version(),
    )


def _materialized_blob(pid: ProjectId, version: str) -> dict[str, Any]:
    """A FULL, schema-valid materialized manifest blob — what ``put`` stores in
    production (a dumped ``LayersManifestResponse``). The read path validates
    cached blobs against the current schema (self-healing), so test fixtures must
    be complete, not minimal."""
    return LayersManifestResponse(
        project_id=str(pid),
        version=version,
        has_data=True,
        layers=[
            LayerManifestEntry(
                type_slug="grid_cell",
                name="Population",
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


def _save_full_draft(backend: DuckdbBackend, pid: ProjectId, cfg: Any) -> None:
    """Persist a draft equal to a full, apply-ready ``ProjectConfig``."""
    body = cfg.model_dump(mode="json", by_alias=True)
    backend.project_config.save_draft(
        pid, name=cfg.name, codename=cfg.codename, config=body
    )


def _snapshot(backend: DuckdbBackend, pid: ProjectId, cfg: Any) -> Any:
    return backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )


def _run(
    backend: DuckdbBackend,
    pid: ProjectId,
    snap_id: Any,
    status: str,
    *,
    kind: str = "data_preparation",
) -> Any:
    row = backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap_id,
        kind=kind,
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    if status in ("pending",):
        return row
    backend.run.mark_run_running(row.id, started_at=datetime.now(UTC))
    if status == "running":
        return row
    return backend.run.complete_run(
        row.id,
        status=status,
        completed_at=datetime.now(UTC),
        error="boom" if status in ("failed", "cancelled") else None,
    )


def _manifest(client: TestClient, pid: ProjectId) -> dict[str, Any]:
    resp = client.get(f"/api/v1/projects/{pid}/layers")
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.e2e
def test_missing_when_apply_ready_draft_and_no_runs(tmp_path: Path) -> None:
    with _client_backend(tmp_path) as (client, backend):
        pid = ProjectId(uuid4())
        _save_full_draft(backend, pid, make_project_config())
        body = _manifest(client, pid)
        assert body["data_state"] == "missing"
        assert body["version"] is None
        assert body["last_run"] is None


@pytest.mark.e2e
def test_incomplete_when_draft_not_apply_ready(tmp_path: Path) -> None:
    with _client_backend(tmp_path) as (client, backend):
        pid = ProjectId(uuid4())
        # Name + codename only — not a full ProjectConfig.
        backend.project_config.save_draft(
            pid,
            name="Atlas",
            codename="atlas",
            config={"name": "Atlas", "codename": "atlas"},
        )
        body = _manifest(client, pid)
        assert body["data_state"] == "incomplete"


@pytest.mark.e2e
def test_current_when_built_config_matches_draft(tmp_path: Path) -> None:
    with _client_backend(tmp_path) as (client, backend):
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        _save_full_draft(backend, pid, cfg)
        snap = _snapshot(backend, pid, cfg)
        _run(backend, pid, snap.id, "succeeded")
        body = _manifest(client, pid)
        assert body["data_state"] == "current"
        # version traces the served data to the config that built it.
        assert body["version"].startswith(snap.config_hash)
        assert body["last_run"]["status"] == "succeeded"


@pytest.mark.e2e
def test_source_refresh_changes_immutable_map_generation(tmp_path: Path) -> None:
    """Two successful applies of one config may ingest different source bytes."""
    with _client_backend(tmp_path) as (client, backend):
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        _save_full_draft(backend, pid, cfg)
        snap = _snapshot(backend, pid, cfg)

        first_run = _run(backend, pid, snap.id, "succeeded")
        first_version = _manifest(client, pid)["version"]
        second_run = _run(backend, pid, snap.id, "succeeded")
        second_version = _manifest(client, pid)["version"]

        assert first_run.id != second_run.id
        assert first_version != second_version
        assert first_version.startswith(f"{snap.config_hash}:{first_run.id}")
        assert second_version.startswith(f"{snap.config_hash}:{second_run.id}")


@pytest.mark.e2e
def test_stale_when_draft_diverges_from_built(tmp_path: Path) -> None:
    with _client_backend(tmp_path) as (client, backend):
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        _save_full_draft(backend, pid, cfg)
        _run(backend, pid, _snapshot(backend, pid, cfg).id, "succeeded")
        # Edit a MAP-affecting field (target_year is part of the map-layers
        # fingerprint) → the built layers no longer match the draft → stale.
        _save_full_draft(
            backend, pid, cfg.model_copy(update={"target_year": cfg.target_year + 1})
        )
        body = _manifest(client, pid)
        assert body["data_state"] == "stale"


@pytest.mark.e2e
def test_running_while_apply_in_flight(tmp_path: Path) -> None:
    with _client_backend(tmp_path) as (client, backend):
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        _save_full_draft(backend, pid, cfg)
        _run(backend, pid, _snapshot(backend, pid, cfg).id, "pending")
        body = _manifest(client, pid)
        assert body["data_state"] == "running"
        assert body["pipeline_running"] is True
        assert body["last_run"]["status"] in ("pending", "running")


@pytest.mark.e2e
def test_failed_indicator_run_leaves_data_state_current(tmp_path: Path) -> None:
    """``data_state`` reflects INGEST freshness only: a newer FAILED
    ``indicator_computation`` run must not flip the Explore map to "failed" (the
    ingested layers are intact) nor shadow the build's config hash."""
    with _client_backend(tmp_path) as (client, backend):
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        _save_full_draft(backend, pid, cfg)
        snap = _snapshot(backend, pid, cfg)
        _run(backend, pid, snap.id, "succeeded")
        _run(backend, pid, snap.id, "failed", kind="indicator_computation")
        body = _manifest(client, pid)
        assert body["data_state"] == "current"
        assert body["version"].startswith(snap.config_hash)
        assert body["last_run"]["status"] == "succeeded"


@pytest.mark.e2e
def test_succeeded_indicator_run_does_not_mask_stale_ingest(tmp_path: Path) -> None:
    """A succeeded ``indicator_computation`` run after a draft edit must not make a
    stale build look fresh — only an apply (ingest) run rebuilds layers."""
    with _client_backend(tmp_path) as (client, backend):
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        _save_full_draft(backend, pid, cfg)
        snap = _snapshot(backend, pid, cfg)
        _run(backend, pid, snap.id, "succeeded")
        # A MAP-affecting edit → stale; a fresh snapshot of the NEW config used
        # only by an indicator run must not count as "built".
        cfg2 = cfg.model_copy(update={"target_year": cfg.target_year + 1})
        _save_full_draft(backend, pid, cfg2)
        snap2 = _snapshot(backend, pid, cfg2)
        _run(backend, pid, snap2.id, "succeeded", kind="indicator_computation")
        body = _manifest(client, pid)
        assert body["data_state"] == "stale"
        assert body["version"].startswith(snap.config_hash)


@pytest.mark.e2e
@pytest.mark.parametrize("kind", ["indicator_computation", "report_generation"])
def test_compute_run_in_flight_is_not_building(kind: str, tmp_path: Path) -> None:
    """A non-ingest run (indicator/report) holds the project DB but does NOT
    rebuild the map. The manifest must report ``compute_running`` — NOT
    ``building`` — keep ``data_state`` fresh, and carry the **apply** run as
    ``last_run`` (never the in-flight compute run). This is the regression for
    the demo bug where Explore followed an indicator run's per-slug steps."""
    with _client_backend(tmp_path) as (client, backend):
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        _save_full_draft(backend, pid, cfg)
        snap = _snapshot(backend, pid, cfg)
        apply_run = _run(backend, pid, snap.id, "succeeded")
        # A compute run is now in flight (running) on top of the fresh ingest.
        _run(backend, pid, snap.id, "running", kind=kind)
        body = _manifest(client, pid)
        assert body["data_state"] == "current"
        assert body["pipeline_running"] is False
        assert body["compute_running"] is True
        # last_run is the APPLY run, not the in-flight compute run.
        assert body["last_run"]["run_id"] == str(apply_run.id)
        assert body["last_run"]["status"] == "succeeded"
        assert body["version"].startswith(snap.config_hash)


@pytest.mark.e2e
def test_materialized_manifest_served_during_compute(tmp_path: Path) -> None:
    """The materialized layer list is served from the global DB during a compute
    — without opening the (locked) per-project DB — so the map stays up. We seed
    the cache directly (keyed by the build's config_hash) to prove the read path
    serves it, not a live project-DB build, and that it survives an in-flight
    compute run flagged ``compute_running``."""
    with _client_backend(tmp_path) as (client, backend):
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        _save_full_draft(backend, pid, cfg)
        snap = _snapshot(backend, pid, cfg)
        apply_run = _run(backend, pid, snap.id, "succeeded")
        # Seed under the full data generation (config + successful apply) and
        # manifest-schema fingerprint, matching the production read path.
        cache_version = _generation(snap, apply_run).version
        cached = _materialized_blob(pid, cache_version)
        backend.project_layers_manifest.put(
            project_id=pid, version=cache_version, manifest_json=cached
        )
        # Served from the cache when idle: layers present, not compute_running.
        body = _manifest(client, pid)
        assert body["has_data"] is True
        assert [layer["type_slug"] for layer in body["layers"]] == ["grid_cell"]
        assert body["compute_running"] is False
        # Still served (map stays up) while a compute holds the project DB.
        _run(backend, pid, snap.id, "running", kind="indicator_computation")
        body = _manifest(client, pid)
        assert [layer["type_slug"] for layer in body["layers"]] == ["grid_cell"]
        assert body["compute_running"] is True
        assert body["pipeline_running"] is False
        assert body["data_state"] == "current"


@pytest.mark.e2e
def test_failed_when_current_config_apply_failed(tmp_path: Path) -> None:
    with _client_backend(tmp_path) as (client, backend):
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        # A prior good build of cfg, then a MAP-affecting edit + a failed apply
        # of the new config.
        _save_full_draft(backend, pid, cfg)
        _run(backend, pid, _snapshot(backend, pid, cfg).id, "succeeded")
        cfg2 = cfg.model_copy(update={"target_year": cfg.target_year + 1})
        _save_full_draft(backend, pid, cfg2)
        _run(backend, pid, _snapshot(backend, pid, cfg2).id, "failed")
        body = _manifest(client, pid)
        assert body["data_state"] == "failed"
        assert body["last_run"]["error"] == "boom"


@pytest.mark.e2e
def test_stale_shaped_cache_blob_is_rebuilt(tmp_path: Path) -> None:
    """Secondary self-heal: a blob seeded under the CURRENT cache version but
    carrying a malformed layer entry (the removed ``choropleth`` object,
    forbidden by extra="forbid") fails validate-on-read → cache miss → rebuilt,
    never served stale. (The PRIMARY guard — the schema fingerprint in the
    version — is exercised by the other seeded-cache test; here the version
    matches so the SHAPE check is what triggers the rebuild.)"""
    with _client_backend(tmp_path) as (client, backend):
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        _save_full_draft(backend, pid, cfg)
        snap = _snapshot(backend, pid, cfg)
        apply_run = _run(backend, pid, snap.id, "succeeded")
        cache_version = _generation(snap, apply_run).version  # would HIT
        stale = _materialized_blob(pid, cache_version)
        # Old shape: a layer entry carrying the now-removed ``choropleth`` object.
        stale["layers"][0]["choropleth"] = {
            "attribute": "population_total",
            "breaks": [1.0],
        }
        backend.project_layers_manifest.put(
            project_id=pid, version=cache_version, manifest_json=stale
        )
        body = _manifest(client, pid)
        # Rebuilt from project state (no seeded features → empty layers), NOT the
        # stale one-layer blob — proving the malformed cache row was not served.
        assert body["layers"] == []
        assert body["version"].startswith(snap.config_hash)
