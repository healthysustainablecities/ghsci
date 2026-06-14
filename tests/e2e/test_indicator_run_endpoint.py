"""Tier 5 — ``POST /api/v1/projects/{id}/indicators/run``.

The ingest/indicator pipeline split: apply runs are ingest-only, and this
endpoint launches the separate ``indicator_only`` run against the last
successful ingest's snapshot. Loader execution is stubbed (``stub_apply_chain``)
— the endpoint, planner probes, orchestrator, and IndicatorWorker all run for
real against the MemoryBackend.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.api.routes.indicators import _indicator_identity
from ghsci.settings import RegionFromBounds
from ghsci.storage.ids import IngestionRunId, ProjectId
from ghsci.storage.interfaces.observation import ObservationWrite
from ghsci.storage.memory import MemoryBackend
from ghsci.testing import make_project_config


def _payload() -> dict:
    return make_project_config(
        name="Mini",
        codename="mini",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.2, 0.2)),
        target_year=2024,
    ).model_dump(mode="json", by_alias=True)


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(MemoryBackend()))


def _ingest(client: TestClient, pid: str) -> dict[str, Any]:
    """Drive a (stubbed) ingest apply to terminal success."""
    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(),
        headers={"Prefer": "wait=10"},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    return body


def _seed_population_observations(
    backend: MemoryBackend, pid: str, stub_state: dict[str, Any]
) -> None:
    """Attach ``population_total`` observations to the stub-ingested grid
    cells so ``population_per_sqkm`` becomes schedulable — the stub loaders
    write features only."""
    pb = backend.open_project_backend(ProjectId(uuid4().__class__(pid)))
    cells = pb.feature.list_current_features(feature_type_slug="grid_cell")
    assert cells, "stub ingest produced no grid cells"
    src_id = stub_state["args"]["sources"]["grid_cells"]
    run_id = IngestionRunId(uuid4())
    pb.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=cell.id,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=100.0,
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=datetime.now(UTC),
            )
            for cell in cells
        ]
    )


@pytest.mark.e2e
def test_indicator_run_before_ingest_is_409_ingest_required(
    client: TestClient,
) -> None:
    """A project that exists but has never successfully ingested has nothing
    to compute against."""
    pid = str(uuid4())
    backend = client.app.state.backend
    backend.project_config.save_draft(
        ProjectId(uuid4().__class__(pid)),
        name="Mini",
        codename="mini",
        config={"name": "Mini", "codename": "mini"},
    )

    response = client.post(f"/api/v1/projects/{pid}/indicators/run")
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "ingest_required"


@pytest.mark.e2e
def test_indicator_run_unknown_project_is_404(client: TestClient) -> None:
    response = client.post(f"/api/v1/projects/{uuid4()}/indicators/run")
    assert response.status_code == 404, response.text


@pytest.mark.e2e
def test_indicator_run_end_to_end(client: TestClient, stub_apply_chain) -> None:
    """Ingest (stub, no indicator tasks) → seed observations → indicator run
    computes ``population_per_sqkm`` for real: ``indicator_only`` run kind,
    only ``indicator_compute`` tasks, result rows written."""
    pid = str(uuid4())
    apply_body = _ingest(client, pid)

    backend = client.app.state.backend
    # The ingest run scheduled NO indicator tasks.
    ingest_tasks = client.get(f"/api/v1/runs/{apply_body['run_id']}/tasks").json()[
        "items"
    ]
    assert ingest_tasks, "ingest run has no tasks"
    assert all(t["kind"] == "loader_step" for t in ingest_tasks)

    _seed_population_observations(backend, pid, stub_apply_chain)

    response = client.post(
        f"/api/v1/projects/{pid}/indicators/run",
        headers={"Prefer": "wait=10"},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["indicator_count"] >= 1
    assert body["snapshot_id"] == apply_body["snapshot_id"]
    run_id = body["run_id"]
    assert response.headers["Location"] == f"/api/v1/runs/{run_id}"

    detail = client.get(f"/api/v1/runs/{run_id}").json()
    assert detail["kind"] == "indicator_only"
    assert detail["status"] == "succeeded"

    tasks = client.get(f"/api/v1/runs/{run_id}/tasks").json()["items"]
    assert tasks, "indicator run has no tasks"
    assert all(t["kind"] == "indicator_compute" for t in tasks)
    slugs = [t["node_ref"] for t in tasks]
    assert "population_per_sqkm" in slugs

    # Result rows actually landed in the project DB.
    pb = backend.open_project_backend(ProjectId(uuid4().__class__(pid)))
    rs = pb.indicator_result.find_current_succeeded_result_set(
        indicator_slug="population_per_sqkm",
        scenario_id=None,
        network_mode="walking",
    )
    assert rs is not None
    assert pb.indicator_result.list_results(rs.id)


@pytest.mark.e2e
def test_indicator_run_without_schedulable_indicators_is_422(
    client: TestClient, stub_apply_chain
) -> None:
    """The stub ingest writes features but no observations — no registered
    indicator's inputs are satisfiable, and no run row is opened."""
    pid = str(uuid4())
    _ingest(client, pid)

    response = client.post(f"/api/v1/projects/{pid}/indicators/run")
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "no_schedulable_indicators"

    backend = client.app.state.backend
    runs = backend.run.list_for_project(
        ProjectId(uuid4().__class__(pid)), kind="indicator_only"
    )
    assert runs == []


@pytest.mark.e2e
def test_indicator_listing_reflects_computed_status(
    client: TestClient, stub_apply_chain
) -> None:
    """``GET …/indicators`` lists the full active catalog; ``computed``
    flips for the slug an indicator run produced and carries its
    result_set_id."""
    pid = str(uuid4())
    _ingest(client, pid)
    backend = client.app.state.backend
    _seed_population_observations(backend, pid, stub_apply_chain)

    before = client.get(f"/api/v1/projects/{pid}/indicators")
    assert before.status_code == 200, before.text
    before_body = before.json()
    assert before_body["ingested"] is True
    assert before_body["network_mode"] == "walking"
    by_slug = {i["slug"]: i for i in before_body["items"]}
    assert "population_per_sqkm" in by_slug
    assert not any(i["computed"] for i in before_body["items"])

    # Per-indicator config surface for the web UI: parameter schema + variant
    # pairing. A distance producer carries a non-empty JSON schema with its
    # known knobs and has no legacy twin; an access score is paired modern↔legacy.
    dist = by_slug["sp_distance_fresh_food_market_m"]
    assert dist["is_legacy"] is False
    assert dist["variant_slug"] is None  # distance producers have no legacy twin
    schema_props = dist["parameters_schema"].get("properties", {})
    assert "accessibility_distance_m" in schema_props
    assert "sample_point_snap" in schema_props
    modern_score = by_slug["sp_access_fresh_food_market_score"]
    assert modern_score["is_legacy"] is False
    assert modern_score["variant_slug"] == "sp_access_fresh_food_market_score__legacy"
    legacy_score = by_slug["sp_access_fresh_food_market_score__legacy"]
    assert legacy_score["is_legacy"] is True
    assert legacy_score["variant_slug"] == "sp_access_fresh_food_market_score"

    run = client.post(
        f"/api/v1/projects/{pid}/indicators/run", headers={"Prefer": "wait=10"}
    )
    assert run.json()["status"] == "succeeded"

    after = client.get(f"/api/v1/projects/{pid}/indicators").json()
    item = {i["slug"]: i for i in after["items"]}["population_per_sqkm"]
    assert item["computed"] is True
    assert item["result_set_id"]
    assert item["completed_at"]
    assert item["network_mode"] == "walking"


@pytest.mark.e2e
def test_indicator_listing_pipeline_running_409(
    client: TestClient, stub_apply_chain
) -> None:
    """An in-flight run holds the project DB — the listing must 409 with
    ``pipeline_running`` instead of colliding with the worker's lock."""
    pid = str(uuid4())
    apply_body = _ingest(client, pid)
    backend = client.app.state.backend
    backend.run.open_run(
        project_id=ProjectId(uuid4().__class__(pid)),
        config_snapshot_id=uuid4().__class__(apply_body["snapshot_id"]),
        kind="indicator_only",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    response = client.get(f"/api/v1/projects/{pid}/indicators")
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "pipeline_running"


@pytest.mark.e2e
def test_indicator_run_in_flight_replay_and_conflict(
    client: TestClient, stub_apply_chain
) -> None:
    """Same-identity in-flight indicator run → idempotent 202 replay of the
    existing run; any other in-flight identity → 409 conflict."""
    pid = str(uuid4())
    apply_body = _ingest(client, pid)
    backend = client.app.state.backend
    project_pid = ProjectId(uuid4().__class__(pid))
    snap = backend.project_config.get_snapshot(
        uuid4().__class__(apply_body["snapshot_id"])
    )

    # Seed an in-flight indicator run with the identity the route derives.
    in_flight = backend.run.open_run(
        project_id=project_pid,
        config_snapshot_id=snap.id,
        kind="indicator_only",
        intent_json={
            "source": "api",
            "identity_hash": _indicator_identity(snap.config_hash),
            "indicator_slugs": ["population_per_sqkm"],
        },
        scenario_id=None,
        created_by="api",
        code_version="t",
    )

    replay = client.post(f"/api/v1/projects/{pid}/indicators/run")
    assert replay.status_code == 202, replay.text
    assert replay.json()["run_id"] == str(in_flight.id)
    assert replay.json()["indicator_count"] == 1

    # Flip the in-flight run's identity → the same POST now conflicts.
    backend.run.complete_run(
        in_flight.id, status="cancelled", completed_at=datetime.now(UTC)
    )
    backend.run.open_run(
        project_id=project_pid,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={"source": "api", "identity_hash": "some-other-apply"},
        scenario_id=None,
        created_by="api",
        code_version="t",
    )
    conflict = client.post(f"/api/v1/projects/{pid}/indicators/run")
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "in_flight_config_conflict"
