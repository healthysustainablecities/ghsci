"""Tier 5 — the layers manifest's ``data_state`` freshness verdict.

The whole state machine the Explore UI renders: missing / incomplete / current
/ stale / running / failed.

These used to seed run rows directly, because the verdict was computed from run
history plus config hashes. It is not any more — freshness comes from workflow
phase *publications*, and the read model refuses to answer without the control
plane. So each state is now produced the way production produces it: by running
a real workflow over a stubbed loader chain, then editing the draft, or failing
the chain, or asking mid-flight.

That is a better test than it was. Seeding a run row asserted the read model
agreed with a fixture; driving the workflow asserts it agrees with what
actually happened.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.settings import RegionFromBounds
from ghsci.storage.ids import ProjectId
from tests.e2e.conftest import (
    run_workflow,
    seed_draft,
    start_workflow,
    wait_for_workflow,
    workflow_config,
)

pytestmark = pytest.mark.e2e

_LARGER_REGION = RegionFromBounds(bbox=(0.0, 0.0, 0.3, 0.3))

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


def _data_state(client: TestClient, pid: str) -> str:
    response = client.get(f"/api/v1/projects/{pid}/layers")
    assert response.status_code == 200, response.text
    return response.json()["data_state"]


def _settle(client: TestClient, pid: str) -> None:
    """Let whatever workflow is active finish, so the next read is not racing it
    and teardown does not close the databases under a dispatch thread."""
    state = client.get(f"/api/v1/projects/{pid}/workflow-state").json()
    if state and state["status"] not in ("succeeded", "failed", "cancelled"):
        wait_for_workflow(client, state["workflow_run_id"])


def test_missing_when_the_draft_is_ready_but_nothing_has_run(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """A complete draft with no build behind it. The user can apply; there is
    simply nothing to show yet."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    assert _data_state(workflow_client, pid) == "missing"


def test_incomplete_when_the_draft_could_not_be_applied(
    workflow_client: TestClient, tmp_path: Path
) -> None:
    """Distinct from ``missing``: nothing has run *and* nothing could, so the UI
    points at the settings still to fill rather than offering a run."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, {"name": "Half", "codename": f"half-{pid[:8]}"})

    assert _data_state(workflow_client, pid) == "incomplete"


def test_current_when_the_built_config_still_matches_the_draft(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "succeeded"

    assert _data_state(workflow_client, pid) == "current"


def test_stale_when_the_draft_diverges_from_what_was_built(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """The map on screen was built from a configuration the user has since
    changed. Reporting it current would be a lie about what they are seeing."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "succeeded"
    assert _data_state(workflow_client, pid) == "current"

    # A setting the map's loaders are built from (the year would not do: with an
    # uploaded raster it feeds none of them).
    seed_draft(workflow_client, pid, workflow_config(tmp_path, region=_LARGER_REGION))

    assert _data_state(workflow_client, pid) == "stale"


def test_running_while_a_data_preparation_phase_is_in_flight(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """Mid-build the map is being rebuilt, so the manifest says so instead of
    serving the previous generation as though it were current."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    accepted, created = start_workflow(workflow_client, pid, **_DATA_PREP)
    assert accepted == 202, created
    state = _data_state(workflow_client, pid)

    # The stub chain can finish before the read lands; both answers are honest.
    # What must never appear mid-build is a stale or failed verdict.
    assert state in ("running", "current"), state
    wait_for_workflow(workflow_client, created["workflow_run_id"])


def test_failed_when_the_current_config_could_not_be_built(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain_failing: Any
) -> None:
    """A build that failed for the configuration the user still holds is a
    failure they need to see — not ``missing``, which reads as "press the
    button"."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "failed"

    assert _data_state(workflow_client, pid) == "failed"


def test_a_failed_indicator_phase_does_not_disturb_the_map_verdict(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """``data_state`` reports INGEST freshness only.

    A later indicator phase failing says nothing about whether the map layers
    are current — they were built by the ingest and still match the draft.
    Letting an indicator failure flip Explore to "failed" is the bug this
    guards.
    """
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "succeeded"

    start_workflow(workflow_client, pid, **_INDICATORS)
    _settle(workflow_client, pid)

    assert _data_state(workflow_client, pid) == "current"


def test_a_succeeded_indicator_phase_does_not_mask_a_stale_ingest(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """The mirror case, and the more dangerous direction: newer indicator work
    must not make an out-of-date map look current."""
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "succeeded"

    seed_draft(workflow_client, pid, workflow_config(tmp_path, region=_LARGER_REGION))
    start_workflow(workflow_client, pid, **_INDICATORS)
    _settle(workflow_client, pid)

    assert _data_state(workflow_client, pid) == "stale"


def test_each_build_gets_its_own_immutable_manifest_generation(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """Two successful builds of one configuration are not interchangeable.

    They may have ingested different source bytes — that is exactly what
    "Refresh sources" is for — so the manifest version has to change even though
    the config hash did not, or the second build would be served from the
    first's cache.
    """
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "succeeded"
    first = workflow_client.get(f"/api/v1/projects/{pid}/layers").json()["version"]
    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "succeeded"
    second = workflow_client.get(f"/api/v1/projects/{pid}/layers").json()["version"]

    assert first and second
    assert first != second, "a rebuild reused the previous generation"


def test_a_cached_manifest_of_the_wrong_shape_is_rebuilt_not_served(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """Validate-on-read self-heal.

    A blob stored under the CURRENT version but carrying a layer entry of an
    older shape must fail validation and be rebuilt. The version fingerprint is
    the primary guard; this is the case it cannot catch, because the version
    matches and only the shape is wrong.
    """
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "succeeded"

    fresh = workflow_client.get(f"/api/v1/projects/{pid}/layers").json()
    poisoned = dict(fresh)
    poisoned["layers"] = [
        {
            **(fresh["layers"][0] if fresh["layers"] else {"type_slug": "grid_cell"}),
            # A field the model removed; extra="forbid" rejects it on read.
            "choropleth": {"attribute": "population_total", "breaks": [1.0]},
        }
    ]
    workflow_client.app.state.backend.project_layers_manifest.put(
        project_id=ProjectId(UUID(pid)),
        version=fresh["version"],
        manifest_json=poisoned,
    )

    rebuilt = workflow_client.get(f"/api/v1/projects/{pid}/layers").json()

    assert rebuilt["version"] == fresh["version"]
    assert all("choropleth" not in layer for layer in rebuilt["layers"]), (
        "the malformed cache row was served instead of being rebuilt"
    )


def test_the_manifest_is_still_served_while_indicators_compute(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """An indicator phase runs IN PROCESS precisely so the map stays readable.

    A 409 here would blank Explore for the whole compute, which is the failure
    the in-process choice exists to avoid.
    """
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))
    assert run_workflow(workflow_client, pid, **_DATA_PREP)["status"] == "succeeded"

    start_workflow(workflow_client, pid, **_INDICATORS)
    response = workflow_client.get(f"/api/v1/projects/{pid}/layers")

    assert response.status_code == 200, response.text
    assert response.json()["data_state"] == "current"
    _settle(workflow_client, pid)
