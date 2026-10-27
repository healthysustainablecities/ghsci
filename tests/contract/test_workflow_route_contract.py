"""Tier 3 — the workflow creation route.

Driven through a real FastAPI app against a real control plane, because the
things worth checking here are the boundary translations: a domain error
becoming an RFC 9457 problem, "nothing to do" becoming a 200 rather than an
error, and the engine being handed a workflow that is already durable.

The app is assembled by hand rather than through ``create_app``: the executor
has not been repointed onto the workflow model yet, so a full app still wires
the DuckDB run/task tier. Assembling only the workflow surface is what lets this
route be tested before that migration rather than after it.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ghsci.api.analysis_state import AnalysisStateService
from ghsci.api.db_gate import DbExecutionGate
from ghsci.api.dependencies import get_backend
from ghsci.api.errors import (
    ProblemError,
    problem_error_handler,
    register_static_problem_handlers,
)
from ghsci.api.routes.workflow import router, runs_router
from ghsci.settings import ProjectConfig
from ghsci.storage.interfaces.workflow import PhaseOutputRow
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_project_config
from ghsci.workflow.engine import WorkflowExecutionEngine
from ghsci.workflow.registry import build_default_registry
from tests._support.backends import open_backend

pytestmark = pytest.mark.contract

DATA = "data_preparation"
INDICATORS = "indicator_computation"


def _impl() -> dict[str, Any]:
    return {
        "planner": lambda **kwargs: None,
        "launcher": lambda **kwargs: None,
        "fingerprint": lambda **kwargs: "fp",
        "output_validator": lambda **kwargs: None,
    }


class _AnalysisState:
    """Only the one method the route uses."""

    def compute_fingerprints(self, config: Any) -> Any:
        from ghsci.launch.fingerprints import AnalysisFingerprints

        return AnalysisFingerprints(map_layers="fp-map", indicators="fp-ind")


@pytest.fixture
def started() -> list[str]:
    return []


@pytest.fixture
def app(backend_kind: str, tmp_path: Path, started: list[str]) -> Iterator[FastAPI]:
    # A real global tier as well as the control plane: the route reads project
    # identity and the draft from the former and plans against the latter, and
    # faking either would hide the foreign key between them.
    with open_backend(backend_kind, tmp_path / "backend") as backend:
        yield from _app(tmp_path, started, backend)


def _app(tmp_path: Path, started: list[str], duck: Any) -> Iterator[FastAPI]:
    plane = SqliteControlPlane(tmp_path / "global.sqlite")
    registry = build_default_registry(
        data_preparation=_impl(), indicator_computation=_impl()
    )
    instance = FastAPI()
    # Only the two this route can raise. The full app registers more, but
    # pulling create_app in would drag the DuckDB run/task tier with it.
    instance.add_exception_handler(ProblemError, problem_error_handler)
    register_static_problem_handlers(instance)
    instance.include_router(router)
    instance.include_router(runs_router)
    instance.dependency_overrides[get_backend] = lambda: duck
    instance.state.control_plane = plane
    instance.state.phase_registry = registry
    instance.state.analysis_state = _AnalysisState()
    instance.state.workflow_engine = WorkflowExecutionEngine(
        workflows=plane.workflow,
        registry=registry,
        launch=lambda request: started.append(request.phase.phase_key),
        boot_id="boot-1",
    )
    instance.state.worker_supervisor = SimpleNamespace(cancel=lambda _run_id: True)
    instance.state.db_gate = DbExecutionGate(
        max_pending=8, admission_timeout_s=5.0, max_concurrent_execution=1
    )
    instance.state.event_bus = SimpleNamespace(request_cancel=lambda _run_id: None)
    try:
        yield instance
    finally:
        plane.close()


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture
def project(app: FastAPI) -> str:
    """Seeded in the DuckDB tier, which is where project identity lives today.

    The route mirrors it into the control plane, so seeding both here would hide
    whether that mirroring actually happens.
    """
    from ghsci.storage.ids import ProjectId

    pid = ProjectId(uuid4())
    config = make_project_config(name="Las Palmas", codename="las-palmas")
    app.dependency_overrides[get_backend]().project_config.save_draft(
        pid,
        name="Las Palmas",
        codename="las-palmas",
        config=config.model_dump(mode="json"),
        create_if_absent=True,
    )
    return str(pid)


def _post(client: TestClient, project_id: str, **body: Any) -> Any:
    return client.post(f"/api/v1/projects/{project_id}/workflow-runs", json=body)


def test_creating_a_workflow_plans_and_starts_it(
    client: TestClient, project: str, started: list[str]
) -> None:
    """One command; the server works out the sequence."""
    response = _post(client, project)

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "running"
    assert [p["phase_key"] for p in body["phases"]] == [DATA, INDICATORS]
    assert started == [DATA], "the first phase was handed to its launcher"


def test_the_response_separates_execution_from_freshness(
    client: TestClient, project: str
) -> None:
    """A phase can be succeeded and stale at once, so the UI needs both."""
    phases = _post(client, project).json()["phases"]

    assert phases[0]["status"] == "ready"
    assert phases[0]["freshness"] == "missing"


def test_a_second_active_workflow_is_a_conflict(
    client: TestClient, project: str
) -> None:
    _post(client, project)

    response = _post(client, project)

    assert response.status_code == 409


def test_an_identical_retry_returns_the_same_workflow(
    client: TestClient, project: str, started: list[str]
) -> None:
    headers = {"Idempotency-Key": str(uuid4())}
    url = f"/api/v1/projects/{project}/workflow-runs"

    first = client.post(url, json={}, headers=headers).json()
    second = client.post(url, json={}, headers=headers).json()

    assert second["workflow_run_id"] == first["workflow_run_id"]
    assert started == [DATA], "the retry did not start a second run"


def test_the_same_key_with_a_different_body_is_a_conflict(
    client: TestClient, project: str
) -> None:
    headers = {"Idempotency-Key": str(uuid4())}
    url = f"/api/v1/projects/{project}/workflow-runs"
    client.post(url, json={}, headers=headers)

    response = client.post(url, json={"recompute_policy": "always"}, headers=headers)

    # 422, not 409: the draft keeps 409 for a request still in flight.
    assert response.status_code == 422
    assert response.json()["code"] == "idempotency_key_conflict"


def test_a_stale_prerequisite_is_an_rfc_9457_problem(
    client: TestClient, project: str
) -> None:
    """The refusal names what a broader request would have to start from, so
    the client can offer it rather than the server deciding."""
    response = _post(
        client,
        project,
        scope="phase_only",
        start_phase=INDICATORS,
        target_phase=INDICATORS,
    )

    assert response.status_code == 409
    problem = response.json()
    assert problem["code"] == "phase_prerequisite_stale"
    assert problem["context"]["blocking_phase"] == DATA
    assert problem["context"]["recommended_start_phase"] == DATA


def test_an_unknown_project_is_a_404(client: TestClient) -> None:
    assert _post(client, str(uuid4())).status_code == 404


def test_an_unknown_scope_is_rejected(client: TestClient, project: str) -> None:
    assert _post(client, project, scope="whenever").status_code == 422


def test_the_workflow_state_endpoint_reports_durable_state(
    client: TestClient, project: str
) -> None:
    """Read from the control plane, not process memory.

    A client that reconnects after a restart — or was never connected — must
    see the same answer as one that watched the whole thing.
    """
    created = _post(client, project).json()

    state = client.get(f"/api/v1/workflow-runs/{created['workflow_run_id']}").json()

    assert state["workflow_run_id"] == created["workflow_run_id"]
    assert state["status"] == "running"
    assert [p["phase_key"] for p in state["phases"]] == [DATA, INDICATORS]
    # A phase may still be waiting for its planner when first observed, but the
    # durable detail shape is always present and fills as soon as tasks exist.
    assert state["phases"][0]["tasks"] == []


def test_project_state_reattaches_to_the_active_workflow(
    client: TestClient, project: str
) -> None:
    created = _post(client, project).json()

    state = client.get(f"/api/v1/projects/{project}/workflow-state")

    assert state.status_code == 200
    assert state.json()["workflow_run_id"] == created["workflow_run_id"]


def test_workflow_pins_and_mirrors_one_immutable_snapshot(
    app: FastAPI, client: TestClient, project: str
) -> None:
    created = _post(client, project).json()
    plane = app.state.control_plane
    workflow = plane.workflow.get_workflow(created["workflow_run_id"])

    assert workflow is not None
    assert workflow.config_snapshot_id is not None
    snapshot = plane.project_config.get_snapshot(workflow.config_snapshot_id)
    assert str(snapshot.id) == workflow.config_snapshot_id
    assert str(snapshot.project_id) == project


def test_analysis_freshness_reads_workflow_publications_not_legacy_runs(
    app: FastAPI, client: TestClient, project: str
) -> None:
    """Workflow phases deliberately do not create duplicate legacy run rows."""
    created = _post(client, project).json()
    plane = app.state.control_plane
    workflow = plane.workflow.get_workflow(created["workflow_run_id"])
    assert workflow is not None
    phases = {p.phase_key: p for p in plane.workflow.list_phases(workflow.id)}
    backend = app.dependency_overrides[get_backend]()
    config = ProjectConfig.model_validate(
        backend.project_config.get_draft(workflow.project_id)
    )
    desired = AnalysisStateService(backend).compute_fingerprints(config)
    now = datetime.now(UTC)

    for generation, (key, fingerprint) in enumerate(
        ((DATA, desired.map_layers), (INDICATORS, desired.indicators)), start=1
    ):
        phase = phases[key]
        plane.phase_output.publish(
            PhaseOutputRow(
                id=str(uuid4()),
                project_id=project,
                scenario_id=None,
                scenario_key="",
                phase_key=key,
                phase_version=phase.phase_version,
                generation=generation,
                phase_run_id=phase.id,
                input_fingerprint=fingerprint,
                created_at=now,
            ),
            invalidates=[INDICATORS] if key == DATA else [],
            now=now,
        )
    plane.workflow.set_workflow_status(
        workflow.id, status="succeeded", expected="running", completed_at=now
    )

    state = AnalysisStateService(
        backend,
        workflow_outputs=plane.phase_output,
        workflow_repository=plane.workflow,
        phase_registry=app.state.phase_registry,
    ).get_state(workflow.project_id)

    assert state.map_layers.status == "current"
    assert state.indicators.status == "current"
    # No result sets exist in this fixture's project database, and overall
    # folds the results component now — reporting "current" with nothing to
    # show was exactly the dashboard-says-Ready / page-says-No-results split.
    assert state.results.status == "missing"
    assert state.overall_status == "missing"


def test_analysis_state_surfaces_the_latest_workflow_failure_after_reload(
    app: FastAPI, client: TestClient, project: str
) -> None:
    created = _post(client, project).json()
    plane = app.state.control_plane
    workflow = plane.workflow.get_workflow(created["workflow_run_id"])
    assert workflow is not None
    first = plane.workflow.list_phases(workflow.id)[0]
    now = datetime.now(UTC)
    plane.workflow.complete_phase(first.id, status="failed", now=now, error="boom")
    app.state.workflow_engine.advance(workflow.id)

    backend = app.dependency_overrides[get_backend]()
    state = AnalysisStateService(
        backend,
        workflow_outputs=plane.phase_output,
        workflow_repository=plane.workflow,
        phase_registry=app.state.phase_registry,
    ).get_state(workflow.project_id)

    assert state.map_layers.status == "failed"
    assert state.map_layers.run_id == first.id
    assert state.overall_status == "failed"
    timeline = client.get(f"/api/v1/projects/{project}/workflow-state").json()
    assert timeline["workflow_run_id"] == workflow.id
    assert timeline["status"] == "failed"


@pytest.mark.parametrize(
    "body",
    [
        {"scope": "phase_only"},
        {"scope": "through_descendants"},
        {"scenario_id": "future-scenario"},
        {
            "scope": "phase_only",
            "start_phase": DATA,
            "target_phase": INDICATORS,
        },
    ],
)
def test_invalid_workflow_intent_is_rejected_before_creation(
    client: TestClient, project: str, body: dict[str, Any]
) -> None:
    response = _post(client, project, **body)

    assert response.status_code == 422
    assert client.get(f"/api/v1/projects/{project}/workflow-state").json() is None


def test_cancellation_is_durable_and_idempotent(
    client: TestClient, project: str
) -> None:
    created = _post(client, project).json()
    url = f"/api/v1/workflow-runs/{created['workflow_run_id']}/cancel"

    first = client.post(url)
    second = client.post(url)

    assert first.status_code == 202
    assert first.json()["status"] == "cancellation_requested"
    assert second.status_code == 202
    assert second.json()["status"] == "cancellation_requested"
    state = client.get(f"/api/v1/workflow-runs/{created['workflow_run_id']}").json()
    assert state["status"] == "cancelling"


def test_task_counts_are_per_phase_not_a_single_percentage(
    client: TestClient, project: str
) -> None:
    """The phases measure different things — tasks for data preparation,
    indicators for computation — so one bar spanning both would be a fiction."""
    created = _post(client, project).json()

    phases = client.get(f"/api/v1/workflow-runs/{created['workflow_run_id']}").json()[
        "phases"
    ]

    for phase in phases:
        assert "tasks_total" in phase
        assert "tasks_succeeded" in phase


def test_an_unknown_workflow_run_is_a_404(client: TestClient) -> None:
    assert client.get(f"/api/v1/workflow-runs/{uuid4()}").status_code == 404


def test_state_backfills_phases_the_served_run_does_not_carry(
    app: FastAPI, client: TestClient, project: str
) -> None:
    """A phase-only rerun must not erase its sibling phases' history.

    The state endpoints serve the latest workflow, and a phase_only run plans
    rows only for its own phase — so after an indicator-only rerun the data
    preparation phase vanished from both polls: no start time in the status
    bar, no task list in the inspector. The durable record of the run that
    produced the current output is still there; the response must reach back
    to it for every registry phase the served run does not carry.
    """
    first = _post(client, project).json()
    plane = app.state.control_plane
    workflow = plane.workflow.get_workflow(first["workflow_run_id"])
    assert workflow is not None
    phases = {p.phase_key: p for p in plane.workflow.list_phases(workflow.id)}
    backend = app.dependency_overrides[get_backend]()
    config = ProjectConfig.model_validate(
        backend.project_config.get_draft(workflow.project_id)
    )
    desired = AnalysisStateService(backend).compute_fingerprints(config)
    now = datetime.now(UTC)

    # Drive the first workflow to a published, succeeded end state by hand —
    # the fake launcher runs nothing. Fingerprints must match the desired ones
    # so data preparation reads as current, or the phase_only rerun below is
    # refused for a stale prerequisite.
    for generation, (key, fingerprint) in enumerate(
        ((DATA, desired.map_layers), (INDICATORS, desired.indicators)), start=1
    ):
        phase = phases[key]
        plane.workflow.set_phase_ready(phase.id)
        plane.workflow.claim_phase_start(phase.id, now=now, fingerprint=fingerprint)
        plane.workflow.complete_phase(phase.id, status="succeeded", now=now)
        plane.phase_output.publish(
            PhaseOutputRow(
                id=str(uuid4()),
                project_id=project,
                scenario_id=None,
                scenario_key="",
                phase_key=key,
                phase_version=phase.phase_version,
                generation=generation,
                phase_run_id=phase.id,
                input_fingerprint=fingerprint,
                created_at=now,
            ),
            invalidates=[],
            now=now,
        )
    plane.workflow.set_workflow_status(
        workflow.id, status="succeeded", expected="running", completed_at=now
    )

    second = _post(
        client,
        project,
        scope="phase_only",
        start_phase=INDICATORS,
        target_phase=INDICATORS,
    ).json()

    summary = client.get(f"/api/v1/projects/{project}/workflow-state").json()
    assert summary["workflow_run_id"] == second["workflow_run_id"]
    assert [p["phase_key"] for p in summary["phases"]] == [DATA, INDICATORS]
    backfilled = summary["phases"][0]
    # The exact phase run that produced the current output, clock intact.
    assert backfilled["id"] == phases[DATA].id
    assert backfilled["status"] == "succeeded"
    assert backfilled["started_at"] is not None
    assert backfilled["completed_at"] is not None
    # The summary poll stays counts-only for backfilled phases too.
    assert backfilled["tasks"] == []
    # History beside the run, not work the run will do: it stays out of the
    # client's progress bar.
    assert backfilled["in_run"] is False
    assert summary["phases"][1]["in_run"] is True

    detail = client.get(f"/api/v1/workflow-runs/{second['workflow_run_id']}").json()
    assert [p["phase_key"] for p in detail["phases"]] == [DATA, INDICATORS]
    assert "tasks" in detail["phases"][0]


def test_each_phase_carries_how_long_it_took_last_time(
    app: FastAPI, client: TestClient, project: str
) -> None:
    """Time is the one unit the phases share, so it is what a run-wide progress
    bar can weigh them by. The served run never counts as its own history: its
    phases finishing would otherwise reweigh the bar halfway through."""
    first = _post(client, project).json()
    plane = app.state.control_plane
    phases = {
        p.phase_key: p for p in plane.workflow.list_phases(first["workflow_run_id"])
    }
    start = datetime(2026, 10, 16, 22, 5, tzinfo=UTC)
    for key, seconds in ((DATA, 443), (INDICATORS, 384)):
        phase = phases[key]
        plane.workflow.set_phase_ready(phase.id)
        plane.workflow.claim_phase_start(phase.id, now=start, fingerprint="fp")
        plane.workflow.complete_phase(
            phase.id, status="succeeded", now=start + timedelta(seconds=seconds)
        )
    plane.workflow.set_workflow_status(
        first["workflow_run_id"],
        status="succeeded",
        expected="running",
        completed_at=start + timedelta(seconds=827),
    )
    own = client.get(f"/api/v1/projects/{project}/workflow-state").json()
    assert [p["expected_seconds"] for p in own["phases"]] == [None, None]

    second = _post(client, project).json()

    state = client.get(f"/api/v1/projects/{project}/workflow-state").json()
    assert state["workflow_run_id"] == second["workflow_run_id"]
    assert {p["phase_key"]: p["expected_seconds"] for p in state["phases"]} == {
        DATA: 443.0,
        INDICATORS: 384.0,
    }
    assert all(p["in_run"] for p in state["phases"])


def test_a_phase_is_expected_to_take_the_median_of_its_last_three_runs(
    app: FastAPI, client: TestClient, project: str
) -> None:
    """One run seldom says how long a phase takes: a report once took 168 s
    between runs of 35 and 69 s. The median of the last three holds still (not
    the last run's 20 s); a fourth, older run is out of the window."""
    plane = app.state.control_plane
    start = datetime(2026, 10, 16, 22, 5, tzinfo=UTC)
    for index, seconds in enumerate((900, 35, 168, 20)):
        run = _post(client, project).json()
        began = start + timedelta(hours=index)
        for phase in plane.workflow.list_phases(run["workflow_run_id"]):
            plane.workflow.set_phase_ready(phase.id)
            plane.workflow.claim_phase_start(phase.id, now=began, fingerprint="fp")
            plane.workflow.complete_phase(
                phase.id, status="succeeded", now=began + timedelta(seconds=seconds)
            )
        plane.workflow.set_workflow_status(
            run["workflow_run_id"],
            status="succeeded",
            expected="running",
            completed_at=began + timedelta(seconds=seconds),
        )

    _post(client, project)

    state = client.get(f"/api/v1/projects/{project}/workflow-state").json()
    assert {p["phase_key"]: p["expected_seconds"] for p in state["phases"]} == {
        DATA: 35.0,
        INDICATORS: 35.0,
    }


def test_the_summary_poll_carries_counts_not_task_rows(
    client: TestClient, project: str
) -> None:
    """The always-on poll pays for two integers per phase; the full rows ride
    only on the per-run detail endpoint the opened inspector polls."""
    created = _post(client, project).json()

    summary = client.get(f"/api/v1/projects/{project}/workflow-state").json()
    detail = client.get(f"/api/v1/workflow-runs/{created['workflow_run_id']}").json()

    for phase in summary["phases"]:
        assert phase["tasks"] == []
        assert "tasks_total" in phase
    assert detail["workflow_run_id"] == summary["workflow_run_id"]
    # The engine's fake launcher plans no tasks here; the contract is the
    # field's presence on the detail response, not its population.
    for phase in detail["phases"]:
        assert "tasks" in phase


def test_an_incomplete_draft_does_not_break_the_workflow_polls(
    client: TestClient, app: FastAPI, project: str
) -> None:
    """PUT /draft explicitly accepts partial configs; completeness is
    validated only at apply. Clearing a required setting mid-run used to 4xx
    both polls — the status bar emptied and Cancel disappeared while the
    workflow kept executing. Freshness is simply unanswerable: phases render
    'unavailable', execution state keeps flowing."""
    created = _post(client, project).json()
    app.dependency_overrides[get_backend]().project_config.save_draft(
        project,
        name="Las Palmas",
        codename="las-palmas",
        config={"name": "no longer a valid ProjectConfig"},
        create_if_absent=True,
    )

    summary = client.get(f"/api/v1/projects/{project}/workflow-state")
    detail = client.get(f"/api/v1/workflow-runs/{created['workflow_run_id']}")

    assert summary.status_code == 200, summary.text
    assert detail.status_code == 200, detail.text
    assert all(
        phase["freshness"] == "unavailable" for phase in summary.json()["phases"]
    )


def test_workflow_state_reports_no_wait_when_capacity_is_available(
    client: TestClient, project: str
) -> None:
    """The healthy path must stay silent. This field rides the app's most
    frequent poll, so a non-null value on a run that is simply executing would
    put a permanent 'waiting for capacity' notice on every healthy project."""
    _post(client, project)

    state = client.get(f"/api/v1/projects/{project}/workflow-state").json()

    assert state["waiting_reason"] is None


def test_workflow_state_says_why_a_queued_phase_cannot_start(
    app: FastAPI, client: TestClient, project: str
) -> None:
    """A capacity deferral changes no status by design, so without this the
    client sees `pending` and nothing else — the same shape as a phase nobody
    has started — and the run reads as hung.

    The reason travels to the browser rather than only to the server log,
    because the person who can free the disk is usually the person looking at
    the spinner, not the one tailing journald.
    """
    _post(client, project)
    app.state.workflow_engine = SimpleNamespace(
        capacity_block_reason=lambda _phases: (
            "not enough free disk for an apply worker: 23.1 GB free"
        )
    )

    state = client.get(f"/api/v1/projects/{project}/workflow-state").json()

    assert state["waiting_reason"] == (
        "not enough free disk for an apply worker: 23.1 GB free"
    )
    # The deferral is still invisible in the phase rows themselves — the whole
    # point is that it never touched them.
    assert any(phase["status"] in ("pending", "blocked") for phase in state["phases"])


def test_a_terminal_workflow_never_reports_waiting(
    app: FastAPI, client: TestClient, project: str
) -> None:
    """A cancelled workflow can keep `pending` phase rows it will never run.
    Asking the host about capacity there would tell a user that finished work
    is waiting on disk they do not need to free."""
    created = _post(client, project).json()
    workflow_id = created["workflow_run_id"]
    plane = app.state.control_plane
    plane.workflow.set_workflow_status(
        workflow_id, status="cancelled", completed_at=datetime.now(UTC)
    )
    app.state.workflow_engine = SimpleNamespace(
        capacity_block_reason=lambda _phases: "should not be asked"
    )

    state = client.get(f"/api/v1/projects/{project}/workflow-state").json()

    assert state["status"] == "cancelled"
    assert state["waiting_reason"] is None
