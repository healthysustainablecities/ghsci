"""Tier 5 — ``POST /api/v1/projects/{id}/indicators/run``.

The ingest/indicator pipeline split: apply runs are ingest-only, and this
endpoint launches the separate ``indicator_computation`` run against the last
successful ingest's snapshot. Loader execution is stubbed (``stub_apply_chain``)
— the endpoint, planner probes, orchestrator, and IndicatorWorker all run for
real against the DuckDB backend.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.api.routes.indicators import _indicator_identity
from ghsci.indicators import indicator_registry
from ghsci.settings import RegionFromBounds
from ghsci.settings.indicators import IndicatorSettings
from ghsci.settings.street_network import StreetNetworkConfig
from ghsci.storage.ids import IngestionRunId, ProjectId
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.observation import ObservationWrite
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.skip(  # PORT-TO-WORKFLOW
    reason="drives the deleted legacy run API (POST data-preparation/run / indicators/run / GET+SSE /runs); scenarios must be re-expressed against POST /workflow-runs + the workflow-state poll — tracked follow-up"
)

#: The street-network profile this test's project PINS, and the ``network_mode`` every
#: assertion below expects. ``network_mode`` is derived from ``street_network.profile``
#: (``planner.py``), so pinning a NON-DEFAULT profile here is what makes those assertions
#: mean something: they prove the configured profile reaches the result set and the API,
#: rather than restating whatever the default happens to be.
#:
#: They used to assert the bare string "walking" against an UNPINNED config, which passed
#: only because "walking" was also the default — so when 1ae4db5 moved the default to
#: ``ghsci_pedestrian``, both tests went red and stayed red without pointing at any real
#: defect. Pinned, a future default change cannot break them again.
_NETWORK_PROFILE = "walking"


def _payload(**extra: Any) -> dict:
    return make_project_config(
        name="Mini",
        codename="mini",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.2, 0.2)),
        target_year=2024,
        street_network=StreetNetworkConfig(profile=_NETWORK_PROFILE),
        **extra,
    ).model_dump(mode="json", by_alias=True)


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(create_app(backend))


def _ingest(client: TestClient, pid: str, **payload_extra: Any) -> dict[str, Any]:
    """Drive a (stubbed) ingest apply to terminal success. ``payload_extra`` is
    threaded into the applied config (and thus the snapshot the indicator run
    plans against) — e.g. ``indicators=`` to pin an ``indicators.disabled`` set."""
    response = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run",
        json=_payload(**payload_extra),
        headers={"Prefer": "wait=10"},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    return body


def _seed_population_observations(
    backend: GlobalBackend, pid: str, stub_state: dict[str, Any]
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
    computes ``population_per_sqkm`` for real: ``indicator_computation`` run kind,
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
    assert detail["kind"] == "indicator_computation"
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
        network_mode=_NETWORK_PROFILE,
    )
    assert rs is not None
    assert pb.indicator_result.list_results(rs.id)


@pytest.mark.e2e
def test_indicator_run_completes_in_background_without_held_connection(
    client: TestClient, stub_apply_chain
) -> None:
    """The user's exact scenario: trigger the compute, then *hold nothing* — no
    ``Prefer: wait``, no polling connection (= navigating away / closing the tab)
    — and the run still reaches a terminal status on its own. Proves the
    computation is backgrounded and decoupled from the request that started it
    (the durable run lives in the global DB, dispatched off the request)."""
    pid = str(uuid4())
    _ingest(client, pid)
    backend = client.app.state.backend
    _seed_population_observations(backend, pid, stub_apply_chain)

    # POST WITHOUT Prefer: wait → returns immediately; the request is done.
    resp = client.post(f"/api/v1/projects/{pid}/indicators/run")
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]

    # Nothing is holding the run open now. It must still complete on its own.
    deadline = time.monotonic() + 15.0
    final = None
    while time.monotonic() < deadline:
        final = client.get(f"/api/v1/runs/{run_id}").json()["status"]
        if final in ("succeeded", "partial_success", "failed", "cancelled"):
            break
        time.sleep(0.05)
    assert final == "succeeded", f"backgrounded run did not complete: {final!r}"


@pytest.mark.e2e
def test_in_flight_endpoint_tracks_run_lifecycle(
    client: TestClient, stub_apply_chain
) -> None:
    """``GET …/runs/in-flight`` powers the web app's cross-route reconnect: it
    reports the pending/running run (any kind) and ``null`` once idle/terminal."""
    pid = str(uuid4())
    apply_body = _ingest(client, pid)
    backend = client.app.state.backend
    project_pid = ProjectId(uuid4().__class__(pid))

    # Idle after the apply settled → null.
    idle = client.get(f"/api/v1/projects/{pid}/runs/in-flight")
    assert idle.status_code == 200, idle.text
    assert idle.json() is None

    run = backend.run.open_run(
        project_id=project_pid,
        config_snapshot_id=uuid4().__class__(apply_body["snapshot_id"]),
        kind="indicator_computation",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    body = client.get(f"/api/v1/projects/{pid}/runs/in-flight").json()
    assert body is not None
    assert body["id"] == str(run.id)
    assert body["kind"] == "indicator_computation"
    assert body["status"] in ("pending", "running")

    # Terminal → in-flight is null again (a finished run won't be re-attached).
    backend.run.complete_run(run.id, status="succeeded", completed_at=datetime.now(UTC))
    assert client.get(f"/api/v1/projects/{pid}/runs/in-flight").json() is None


@pytest.mark.e2e
def test_in_flight_endpoint_unknown_project_is_404(client: TestClient) -> None:
    resp = client.get(f"/api/v1/projects/{uuid4()}/runs/in-flight")
    assert resp.status_code == 404, resp.text


@pytest.mark.e2e
def test_indicator_run_without_schedulable_indicators_is_422(
    client: TestClient, stub_apply_chain
) -> None:
    """When the planner resolves zero schedulable indicators, the endpoint is a
    client-visible 422 and no run row is opened.

    The stub ingest writes features (region + grid cells) but no observations.
    That alone no longer starves the planner — ``region_area_sqkm`` needs only a
    ``region`` feature, so a bare-region project has one schedulable indicator.
    To exercise the empty-set branch we disable the entire catalog via
    ``indicators.disabled`` (gathered from the registry so a new indicator can't
    silently reintroduce a schedulable slug and un-cover this path)."""
    pid = str(uuid4())
    all_slugs = [spec.slug for spec in indicator_registry.all_specs()]
    _ingest(client, pid, indicators=IndicatorSettings(disabled=all_slugs))

    response = client.post(f"/api/v1/projects/{pid}/indicators/run")
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "no_schedulable_indicators"

    backend = client.app.state.backend
    runs = backend.run.list_for_project(
        ProjectId(uuid4().__class__(pid)), kind="indicator_computation"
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
    assert before_body["network_mode"] == _NETWORK_PROFILE
    by_slug = {i["slug"]: i for i in before_body["items"]}
    assert "population_per_sqkm" in by_slug
    assert not any(i["computed"] for i in before_body["items"])

    # Per-indicator config surface for the web UI: parameter schema. A distance
    # producer carries a non-empty JSON schema with its known knobs. The
    # indicator set is unified — one slug per metric, no ``__legacy`` twins and
    # no is_legacy/variant_slug pairing fields.
    dist = by_slug["sp_distance_fresh_food_market_m"]
    assert "is_legacy" not in dist
    assert "variant_slug" not in dist
    schema_props = dist["parameters_schema"].get("properties", {})
    assert "accessibility_distance_m" in schema_props
    assert "sample_point_snap" in schema_props
    assert "sp_access_fresh_food_market_score" in by_slug
    assert "sp_access_fresh_food_market_score__legacy" not in by_slug

    run = client.post(
        f"/api/v1/projects/{pid}/indicators/run", headers={"Prefer": "wait=10"}
    )
    assert run.json()["status"] == "succeeded"

    after = client.get(f"/api/v1/projects/{pid}/indicators").json()
    item = {i["slug"]: i for i in after["items"]}["population_per_sqkm"]
    assert item["computed"] is True
    assert item["result_set_id"]
    assert item["completed_at"]
    assert item["network_mode"] == _NETWORK_PROFILE


@pytest.mark.e2e
def test_indicator_listing_readable_during_run(
    client: TestClient, stub_apply_chain
) -> None:
    """The catalog is the in-process registry, so the listing stays READABLE while
    an indicator run holds the project DB — it returns 200 with the full catalog,
    NOT a 409. (Regression: a 409 here made the Indicators page show "Could not
    load indicators" mid-run.) Computed status is omitted (``false``) during the
    run since the per-project DB is locked; the run's live progress conveys it."""
    pid = str(uuid4())
    apply_body = _ingest(client, pid)
    backend = client.app.state.backend
    backend.run.open_run(
        project_id=ProjectId(uuid4().__class__(pid)),
        config_snapshot_id=uuid4().__class__(apply_body["snapshot_id"]),
        kind="indicator_computation",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    response = client.get(f"/api/v1/projects/{pid}/indicators")
    assert response.status_code == 200, response.text
    body = response.json()
    # The full catalog is returned (readable mid-run), with status unknown.
    assert any(i["slug"] == "population_per_sqkm" for i in body["items"])
    assert all(i["computed"] is False for i in body["items"])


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
        kind="indicator_computation",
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
        kind="data_preparation",
        intent_json={"source": "api", "identity_hash": "some-other-apply"},
        scenario_id=None,
        created_by="api",
        code_version="t",
    )
    conflict = client.post(f"/api/v1/projects/{pid}/indicators/run")
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["code"] == "in_flight_config_conflict"
