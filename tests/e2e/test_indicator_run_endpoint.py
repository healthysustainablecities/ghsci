"""Tier 5 — the indicator-computation phase, driven through the workflow API.

The ingest/indicator split survives the workflow migration intact: data
preparation writes canonical rows and schedules no indicator work, and
indicator computation runs separately against what that ingest produced.

What changed is how it is asked for. There is no `POST /indicators/run`; the
client states intent — scope, start phase, target phase — and the server derives
the phases from that and from what is currently fresh. So "run indicators only"
is `scope=phase_only, start_phase=indicator_computation`, and refusing to run it
against a stale or missing ingest is the server's job rather than a precondition
the client checks.

Loader execution is stubbed; the planner probes, orchestrator and
IndicatorWorker all run for real against DuckDB.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.indicators.metrics import indicator_outputs
from ghsci.settings.street_network import StreetNetworkConfig
from ghsci.storage.ids import IngestionRunId, ProjectId
from ghsci.storage.interfaces.observation import ObservationWrite
from tests.e2e.conftest import (
    phase_of,
    run_workflow,
    seed_draft,
    start_workflow,
    wait_for_workflow,
    workflow_config,
)

pytestmark = pytest.mark.e2e

#: The street-network profile this project PINS, and the ``network_mode`` every
#: assertion expects. It is derived from ``street_network.profile``, so pinning a
#: NON-DEFAULT value is what makes those assertions mean something: they prove
#: the configured profile reaches the result set and the API rather than
#: restating whatever the default happens to be.
_NETWORK_PROFILE = "walking"

_DATA_PREP = {
    "scope": "phase_only",
    "start_phase": "data_preparation",
    "target_phase": "data_preparation",
}
_INDICATORS = {
    "scope": "phase_only",
    "start_phase": "indicator_computation",
    "target_phase": "indicator_computation",
}


def _config(tmp_path: Path, **extra: Any) -> dict:
    return workflow_config(
        tmp_path,
        name="Mini",
        codename="mini",
        street_network=StreetNetworkConfig(profile=_NETWORK_PROFILE),
        **extra,
    )


def _ingest(client: TestClient, pid: str, tmp_path: Path, **extra: Any) -> dict:
    """Drive a stubbed ingest phase to success — the prerequisite every
    indicator case here needs, and nothing more."""
    seed_draft(client, pid, _config(tmp_path, **extra))
    state = run_workflow(client, pid, **_DATA_PREP)
    assert state["status"] == "succeeded", state
    return state


def _seed_population_observations(
    client: TestClient, pid: str, stub_state: dict[str, Any]
) -> None:
    """Attach ``population_total`` observations to the stub-ingested grid cells
    so ``population_per_sqkm`` becomes schedulable — the stub loaders write
    features only."""
    backend = client.app.state.backend
    pb = backend.open_project_backend(ProjectId(UUID(pid)))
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


def test_indicators_before_any_ingest_are_refused(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """A project that has never ingested has nothing to compute against.

    The refusal names the blocking phase rather than silently broadening the
    request: running data preparation too might be what the user wants, but
    deciding that turns "recompute indicators" into a fifteen-minute ingest they
    did not ask for.
    """
    pid = str(uuid4())
    seed_draft(workflow_client, pid, _config(tmp_path))

    status, problem = start_workflow(workflow_client, pid, **_INDICATORS)

    assert status == 409, problem
    assert problem["code"] == "phase_prerequisite_stale"
    assert "data_preparation" in repr(problem), problem


def test_nothing_to_compute_leaves_an_incident_naming_the_indicators(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """Every indicator turned off: the phase is refused at launch, and the
    failure screen sends the user to Settings > Indicators on this subtype."""
    from ghsci.indicators import indicator_registry

    pid = str(uuid4())
    _ingest(
        workflow_client,
        pid,
        tmp_path,
        indicators={"disabled": [s.slug for s in indicator_registry.all_specs()]},
    )

    state = run_workflow(workflow_client, pid, **_INDICATORS)

    assert state["status"] == "failed", state
    phase = phase_of(state, "indicator_computation")
    diagnostics = workflow_client.get(f"/api/v1/runs/{phase['id']}/diagnostics")
    assert diagnostics.status_code == 200, diagnostics.text
    root = diagnostics.json()["root_incident"]
    assert root is not None
    assert root["error_subtype"] == "no_schedulable_indicators"


def test_a_directed_profile_leaves_an_incident_naming_the_street_network(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """Cycling and driving networks can be prepared but not used for indicators:
    the phase is refused at launch, and the failure screen sends the user to
    Settings > Street network on this subtype."""
    pid = str(uuid4())
    seed_draft(
        workflow_client,
        pid,
        workflow_config(
            tmp_path,
            name="Mini",
            codename="mini",
            street_network=StreetNetworkConfig(profile="cycling"),
        ),
    )
    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "succeeded"

    state = run_workflow(workflow_client, pid, **_INDICATORS)

    assert state["status"] == "failed", state
    phase = phase_of(state, "indicator_computation")
    diagnostics = workflow_client.get(f"/api/v1/runs/{phase['id']}/diagnostics")
    assert diagnostics.status_code == 200, diagnostics.text
    root = diagnostics.json()["root_incident"]
    assert root is not None
    assert root["error_subtype"] == "directed_network_profile"


def test_an_unknown_project_is_404(workflow_client: TestClient) -> None:
    status, problem = start_workflow(workflow_client, str(uuid4()), **_INDICATORS)

    assert status == 404, problem


def test_indicators_compute_against_a_prior_ingest(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """The split, end to end: the ingest schedules only loader work, and a
    separate indicator phase computes ``population_per_sqkm`` for real."""
    pid = str(uuid4())
    ingest = _ingest(workflow_client, pid, tmp_path)

    prep = phase_of(ingest, "data_preparation")
    assert prep["tasks"], "ingest phase has no tasks"
    assert all(t["task_kind"] == "loader_step" for t in prep["tasks"]), (
        "the ingest phase scheduled indicator work"
    )

    _seed_population_observations(workflow_client, pid, stub_apply_chain)
    state = run_workflow(workflow_client, pid, **_INDICATORS)

    assert state["status"] == "succeeded", state
    computed = phase_of(state, "indicator_computation")
    assert computed["status"] == "succeeded"
    assert computed["tasks"], "indicator phase has no tasks"
    assert all(t["task_kind"] == "indicator_compute" for t in computed["tasks"])
    assert "population_per_sqkm" in [t["node_ref"] for t in computed["tasks"]]


def test_an_indicator_phase_finishes_with_nobody_watching(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """Start the compute and then hold nothing — no polling connection, which is
    what navigating away or closing the tab looks like — and it still reaches a
    terminal status. The work is durable and decoupled from the request that
    started it."""
    pid = str(uuid4())
    _ingest(workflow_client, pid, tmp_path)
    _seed_population_observations(workflow_client, pid, stub_apply_chain)

    accepted, created = start_workflow(workflow_client, pid, **_INDICATORS)
    assert accepted == 202, created

    final = wait_for_workflow(workflow_client, created["workflow_run_id"])
    assert final["status"] == "succeeded", final


def test_workflow_state_tracks_the_project_across_phases(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """``GET …/workflow-state`` is what the web app reconnects to across routes.

    It replaces the retired in-flight run endpoint, and it answers for a
    terminal workflow too — a reload must not erase the execution history from
    the Analysis view.
    """
    pid = str(uuid4())
    assert workflow_client.get(
        f"/api/v1/projects/{pid}/workflow-state"
    ).status_code in (
        404,
        200,
    )

    ingest = _ingest(workflow_client, pid, tmp_path)

    settled = workflow_client.get(f"/api/v1/projects/{pid}/workflow-state").json()
    assert settled is not None
    assert settled["workflow_run_id"] == ingest["workflow_run_id"]
    assert settled["status"] == "succeeded"
    assert phase_of(settled, "data_preparation")["steps_total"] > 0


def test_workflow_state_for_an_unknown_project_is_404(
    workflow_client: TestClient,
) -> None:
    response = workflow_client.get(f"/api/v1/projects/{uuid4()}/workflow-state")

    assert response.status_code == 404, response.text


def test_the_indicator_listing_names_the_built_methodology_s_coverage_gate(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """The share of the analysed days a transit stop needs for the frequent-service
    indicators, under the methodology the project was built with: the map's stop
    card applies it, so its label states what they count."""
    pid = str(uuid4())
    _ingest(workflow_client, pid, tmp_path, methodology="v1")

    listing = workflow_client.get(f"/api/v1/projects/{pid}/indicators").json()
    assert listing["methodology"] == "v1"
    assert listing["gtfs_coverage_gate"] == 0.8


def test_the_indicator_listing_reflects_what_was_computed(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """``GET …/indicators`` lists the full active catalog; ``computed`` flips for
    the slug a phase produced and carries its result_set_id."""
    pid = str(uuid4())
    _ingest(workflow_client, pid, tmp_path)
    _seed_population_observations(workflow_client, pid, stub_apply_chain)

    before = workflow_client.get(f"/api/v1/projects/{pid}/indicators").json()
    assert before["ingested"] is True
    assert before["network_mode"] == _NETWORK_PROFILE
    # The built configuration's methodology (here the default): what makes two
    # cities comparable.
    assert before["methodology"] == "legacy_v4_16"
    assert before["gtfs_coverage_gate"] is None  # legacy gates on headway alone
    by_slug = {i["slug"]: i for i in before["items"]}
    assert "population_per_sqkm" in by_slug
    assert not any(i["computed"] for i in before["items"])

    # The per-indicator config surface the web UI renders: a distance producer
    # carries a non-empty parameter schema with its known knobs. One slug per
    # metric — no `__legacy` twins, no is_legacy/variant_slug pairing fields.
    dist = by_slug["sp_distance_fresh_food_market_m"]
    assert "is_legacy" not in dist
    assert "variant_slug" not in dist
    schema_props = dist["parameters_schema"].get("properties", {})
    assert "accessibility_distance_m" in schema_props
    assert "sample_point_snap" in schema_props
    assert "sp_access_fresh_food_market_score" in by_slug
    assert "sp_access_fresh_food_market_score__legacy" not in by_slug

    assert before["indicators_total"] == len(indicator_outputs(by_slug))
    assert before["indicators_computed"] == 0

    state = run_workflow(workflow_client, pid, **_INDICATORS)
    assert state["status"] == "succeeded"
    # The run counts indicators, not their outputs: `tasks` holds those.
    phase = phase_of(state, "indicator_computation")
    tasks = [task["node_ref"] for task in phase["tasks"]]
    assert 0 < phase["steps_total"] == len(indicator_outputs(tasks)) < len(tasks)
    assert phase["steps_done"] == phase["steps_total"]

    after = workflow_client.get(f"/api/v1/projects/{pid}/indicators").json()
    assert 0 < after["indicators_computed"] <= after["indicators_total"]
    item = {i["slug"]: i for i in after["items"]}["population_per_sqkm"]
    assert item["computed"] is True
    assert item["result_set_id"]
    assert item["completed_at"]
    assert item["network_mode"] == _NETWORK_PROFILE


def test_the_indicator_listing_stays_readable_mid_phase(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """The catalog comes from the in-process registry, so the listing must stay
    readable while a phase holds the project database — 200 with the full
    catalog, not a 409.

    Regression: a 409 here made the Indicators page show "Could not load
    indicators" mid-run.
    """
    pid = str(uuid4())
    _ingest(workflow_client, pid, tmp_path)
    _seed_population_observations(workflow_client, pid, stub_apply_chain)

    accepted, created = start_workflow(workflow_client, pid, **_INDICATORS)
    assert accepted == 202, created

    response = workflow_client.get(f"/api/v1/projects/{pid}/indicators")

    assert response.status_code == 200, response.text
    assert any(i["slug"] == "population_per_sqkm" for i in response.json()["items"])

    # Settle before teardown: a dispatch thread outliving the app's databases
    # logs a wall of "closed database" tracebacks and can flake a later test.
    wait_for_workflow(workflow_client, created["workflow_run_id"])
