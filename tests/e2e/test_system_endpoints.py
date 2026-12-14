"""Tier 5 — ``/api/v1/system/*`` + ``POST /projects/{id}/reset`` routes
(ephemeral DuckDB). Filesystem effects are covered by the Tier-4 DuckDB test;
here we assert the HTTP contract: status codes, the in-flight 409 guard, and that
a reset keeps the project row while a factory reset removes everything.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.ids import IngestionRunId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from ghsci.testing import make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import (
    attach_workflow_plane,
    make_control_plane,
    open_running_data_preparation,
)


def _busy_app(backend: Any, pid: ProjectId, tmp_path: Path) -> Any:
    """An app whose control plane has a live workflow on ``pid``.

    This replaces a helper that inserted a ``pending`` row into the legacy
    DuckDB ``runs`` table. That table has had no writer since the workflow
    cutover, so every 409 it produced in production came from a stale
    pre-cutover row — which is what made project deletion impossible until a
    restart. The guards read the control plane now, so the tests build the
    state the control plane actually holds.
    """
    cfg = make_project_config()
    app = create_app(backend, control_plane=make_control_plane(tmp_path))
    plane = app.state.control_plane
    seed_project(plane.project_config, pid, cfg)
    plane.project_config.create_snapshot(pid, cfg, source="api", code_version="t")
    attach_workflow_plane(app)
    open_running_data_preparation(app.state.control_plane, pid)
    return app


def _seed_stale_population_observation(backend: Any, pid: ProjectId) -> None:
    project_backend = backend.open_project_backend(pid)
    ftype = project_backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    )
    source = project_backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="test",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "Test",
            "attribution": "Test",
            "license": "CC0-1.0",
            "citations": ["Test"],
        },
    )
    poly_wkb = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"
    run1 = IngestionRunId(uuid4())
    [old_feature] = project_backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug="grid_cell",
                source_id=source.id,
                ingestion_run_id=run1,
                geometry_wkb_hex=poly_wkb,
                source_record_ref="old",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    project_backend.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=old_feature.id,
                source_id=source.id,
                ingestion_run_id=run1,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=10.0,
                valid_from=datetime.now(UTC),
            )
        ]
    )
    project_backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug="grid_cell",
                source_id=source.id,
                ingestion_run_id=IngestionRunId(uuid4()),
                geometry_wkb_hex=poly_wkb,
                source_record_ref="new",
                valid_from=datetime.now(UTC),
            )
        ]
    )


@pytest.mark.e2e
def test_storage_usage_returns_zero_without_deployment(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        resp = client.get("/api/v1/system/storage")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body == {"categories": [], "total_bytes": 0, "warnings": []}


@pytest.mark.e2e
def test_capacity_is_db_independent_without_deployment(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        response = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        ).get("/api/v1/system/capacity")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["effective_max"] == 0
        assert body["scratch_derived_max"] is None
        assert body["scratch_free_bytes"] == 0
        assert body["live_workers"] == 0
        assert body["workers"] == []
        assert body["total_memory_bytes"] > 0


@pytest.mark.e2e
def test_clear_cache_and_scratch_return_204(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        assert client.delete("/api/v1/system/cache").status_code == 204
        assert client.delete("/api/v1/system/scratch").status_code == 204


@pytest.mark.e2e
def test_reset_project_returns_204_and_keeps_project(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        pid = str(uuid4())
        client.put(
            f"/api/v1/projects/{pid}/draft?create_if_absent=true",
            json={"name": "Turin", "codename": "turin"},
        )
        resp = client.post(f"/api/v1/projects/{pid}/reset")
        assert resp.status_code == 204, resp.text
        # Identity kept (reset wipes data, not config).
        assert pid in {p["project_id"] for p in client.get("/api/v1/projects").json()}


@pytest.mark.e2e
def test_reset_unknown_project_returns_404(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        resp = client.post(f"/api/v1/projects/{uuid4()}/reset")
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"


@pytest.mark.e2e
def test_reset_in_flight_project_returns_409(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        pid = ProjectId(uuid4())
        client = TestClient(_busy_app(backend, pid, tmp_path))
        resp = client.post(f"/api/v1/projects/{pid}/reset")
        assert resp.status_code == 409
        assert resp.json()["code"] == "conflict"
        # The detail names the workflow, not a generic "a run is in progress".
        assert "workflow" in resp.json()["detail"]


@pytest.mark.e2e
def test_curated_integrity_repair_retires_bad_rows_and_invalidates_manifest(
    tmp_path: Path,
) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        pid = ProjectId(uuid4())
        client.put(
            f"/api/v1/projects/{pid}/draft?create_if_absent=true",
            json={"name": "Las Palmas", "codename": "las-palmas"},
        )
        _seed_stale_population_observation(backend, pid)
        backend.project_layers_manifest.put(
            project_id=pid,
            version="stale",
            manifest_json={"version": "stale", "layers": []},
        )

        audit = client.get(f"/api/v1/projects/{pid}/curated-integrity")
        assert audit.status_code == 200, audit.text
        assert audit.json()["current_observations_on_retired_features"] == 1

        repaired = client.post(f"/api/v1/projects/{pid}/curated-integrity/repair")
        assert repaired.status_code == 200, repaired.text
        body = repaired.json()
        assert body["current_observations_on_retired_features"] == 0
        assert body["choropleth_coverage"][0]["features_missing_current_value"] == 1
        assert backend.project_layers_manifest.get(pid) is None


@pytest.mark.e2e
def test_curated_integrity_repair_unknown_project_returns_404(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        resp = client.post(f"/api/v1/projects/{uuid4()}/curated-integrity/repair")
        assert resp.status_code == 404


@pytest.mark.e2e
def test_curated_integrity_repair_in_flight_project_returns_409(
    tmp_path: Path,
) -> None:
    with duckdb_backend(tmp_path) as backend:
        pid = ProjectId(uuid4())
        client = TestClient(_busy_app(backend, pid, tmp_path))
        resp = client.post(f"/api/v1/projects/{pid}/curated-integrity/repair")
        assert resp.status_code == 409


@pytest.mark.e2e
def test_factory_reset_without_reseed_removes_all_projects(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        for codename in ("turin", "lisbon"):
            client.put(
                f"/api/v1/projects/{uuid4()}/draft?create_if_absent=true",
                json={"name": codename.title(), "codename": codename},
            )
        assert len(client.get("/api/v1/projects").json()) == 2

        resp = client.post(
            "/api/v1/system/reset", json={"confirm": "DELETE EVERYTHING"}
        )
        assert resp.status_code == 204, resp.text
        assert client.get("/api/v1/projects").json() == []


@pytest.mark.e2e
def test_factory_reset_leaves_an_empty_project_list(tmp_path: Path) -> None:
    """Reset re-seeds nothing: the list stays empty until the next startup's
    reconcile puts the built-in example fixture back (``create_app``, used here,
    never runs it). The catalog is packaged code, so it survives the reset.
    """
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        client.put(
            f"/api/v1/projects/{uuid4()}/draft?create_if_absent=true",
            json={"name": "Turin", "codename": "turin"},
        )
        resp = client.post(
            "/api/v1/system/reset", json={"confirm": "DELETE EVERYTHING"}
        )
        assert resp.status_code == 204, resp.text
        assert client.get("/api/v1/projects").json() == []
        # The catalog is unaffected by a reset: it is not stored anywhere.
        assert client.get("/api/v1/templates").json()


@pytest.mark.e2e
def test_factory_reset_requires_the_exact_confirmation_phrase(tmp_path: Path) -> None:
    """The irreversible-action acknowledgement is an API boundary, not UI only."""
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        assert client.post("/api/v1/system/reset").status_code == 400
        assert (
            client.post("/api/v1/system/reset", json={"confirm": "RESET"}).status_code
            == 400
        )
        assert (
            client.post(
                "/api/v1/system/reset", json={"confirm": "DELETE EVERYTHING"}
            ).status_code
            == 204
        )


@pytest.mark.e2e
def test_system_mutations_blocked_by_in_flight_run(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(_busy_app(backend, ProjectId(uuid4()), tmp_path))
        # Every system-wide mutation must refuse while a workflow is live.
        assert client.delete("/api/v1/system/cache").status_code == 409
        assert client.delete("/api/v1/system/scratch").status_code == 409
        assert client.delete("/api/v1/system/indicator-results").status_code == 409
        assert (
            client.post(
                "/api/v1/system/reset", json={"confirm": "DELETE EVERYTHING"}
            ).status_code
            == 409
        )


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_mutation_gets_503_during_reset_while_reads_stay_up(
    tmp_path: Path,
) -> None:
    """The plan's key proof: while a factory reset holds the exclusive maintenance
    lease (the phase where filesystem cleanup runs OUTSIDE the DB gate), a mutating
    request is refused with 503 ``maintenance_in_progress`` + ``Retry-After``, while a
    read stays responsive. Holding the exclusive lease directly stands in for that
    window without needing to pause a real cleanup."""
    with duckdb_backend(tmp_path) as backend:
        app = create_app(backend, control_plane=make_control_plane(tmp_path))
        coordinator = app.state.maintenance
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://t"
        ) as client:
            async with coordinator.exclusive():
                mutation = await client.put(
                    f"/api/v1/projects/{uuid4()}/draft?create_if_absent=true",
                    json={"name": "X", "codename": "x"},
                )
                assert mutation.status_code == 503, mutation.text
                assert mutation.json()["code"] == "maintenance_in_progress"
                assert mutation.headers.get("retry-after")

                read = await client.get("/api/v1/projects")
                assert read.status_code == 200, read.text

        # Lease released → mutations flow again.
        after = await httpx.AsyncClient(transport=transport, base_url="http://t").put(
            f"/api/v1/projects/{uuid4()}/draft?create_if_absent=true",
            json={"name": "Y", "codename": "y"},
        )
        assert after.status_code in (200, 201), after.text


@pytest.mark.e2e
def test_delete_project_indicator_results_status_codes(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        pid = str(uuid4())
        client.put(
            f"/api/v1/projects/{pid}/draft?create_if_absent=true",
            json={"name": "Turin", "codename": "turin"},
        )
        # No results yet → still a successful no-op.
        assert (
            client.delete(f"/api/v1/projects/{pid}/indicator-results").status_code
            == 204
        )
        # Unknown project → 404.
        assert (
            client.delete(f"/api/v1/projects/{uuid4()}/indicator-results").status_code
            == 404
        )


@pytest.mark.e2e
def test_delete_project_indicator_results_in_flight_409(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        pid = ProjectId(uuid4())
        client = TestClient(_busy_app(backend, pid, tmp_path))
        assert (
            client.delete(f"/api/v1/projects/{pid}/indicator-results").status_code
            == 409
        )


@pytest.mark.e2e
def test_delete_all_indicator_results_returns_204(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        assert client.delete("/api/v1/system/indicator-results").status_code == 204
