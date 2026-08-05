"""Shared e2e fixtures.

`stub_apply_chain` lets orchestration-plumbing tests drive the real workflow
endpoint + orchestrator (phase/task rows, publication, idempotency, resume)
without running the real OSM loader chain: it points the data-preparation
thunk's `resolve_apply_args` at a trivial 2-loader stub chain. The HTTP
endpoint, workflow planning and all orchestration machinery still run for
real — only loader *execution* is cheap.

This keeps these tests agnostic to which sources are mandatory: adding a
mandatory source never touches them. Real full-chain fidelity lives in the
Tier-4 auto-fetch / real-chain tests.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ghsci.orchestration.resolver import ResolvedApplyArgs
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.interfaces.workflow import TERMINAL_WORKFLOW_STATUSES
from tests._support.stub_chain import (
    isolate_loaders,
    seed_backend_for_stub_chain,
    stub_apply_args,
)


def _install_stub_resolver(
    monkeypatch: pytest.MonkeyPatch, *, failing: bool
) -> Iterator[dict[str, Any]]:
    """Monkeypatch the workflow thunk's ``resolve_apply_args`` to return the
    stub chain, seeding the project backend it is handed (per project,
    idempotent). The stub loader classes are created once per test (registered
    in an isolated registry) and reused across repeated workflows."""
    state: dict[str, Any] = {}

    def _fake_resolve(
        config: Any, project_backend: Any, **_kwargs: Any
    ) -> ResolvedApplyArgs:
        if "args" not in state:
            seeded = seed_backend_for_stub_chain(project_backend)
            state["args"] = stub_apply_args(seeded, failing=failing)
        return ResolvedApplyArgs(**state["args"])

    with isolate_loaders():
        # phase_thunks imports this inside the factory (from
        # ghsci.orchestration.resolver import resolve_apply_args), so the
        # package attribute is the live lookup at call time.
        monkeypatch.setattr(
            "ghsci.orchestration.resolver.resolve_apply_args", _fake_resolve
        )
        # The stub resolver runs in-process, so force the in-process dispatch
        # path — the monkeypatch can't cross into a worker subprocess. The
        # worker gate is from-imported into the workflow launcher; patch that
        # bound name. (Real subprocess behavior is covered by the dedicated
        # worker tests.)
        monkeypatch.setattr(
            "ghsci.workflow.launchers.should_use_worker",
            lambda _deployment, **_kw: False,
        )
        yield state


@pytest.fixture
def stub_apply_chain(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """The workflow runs a trivial 2-loader chain (no indicators) that succeeds."""
    yield from _install_stub_resolver(monkeypatch, failing=False)


@pytest.fixture
def stub_apply_chain_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[dict[str, Any]]:
    """The stub chain whose grid loader raises — for tests asserting a loader
    failure fails the phase and skips descendants."""
    yield from _install_stub_resolver(monkeypatch, failing=True)


# --- Driving a workflow over HTTP -------------------------------------


@pytest.fixture
def workflow_client(tmp_path: Path) -> Iterator[TestClient]:
    """A client whose app can actually run a workflow.

    ``create_app`` wires no control plane, phase registry or workflow engine —
    those are assembled only by ``create_app_from_deployment`` — so
    ``POST /workflow-runs`` against a bare app raises ``WorkflowUnavailableError``.
    Any test that starts work needs this fixture rather than the ``create_app``
    one its neighbours use for pure reads.

    Entered as a context manager so the lifespan runs: the periodic
    reconciliation sweep it starts is what advances a workflow whose phase
    completed while nothing was polling.
    """
    from ghsci.api.app import create_app_from_deployment

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "uploads_dir": str(tmp_path / "uploads"),
            },
            "cache": {"dir": str(tmp_path / "cache")},
            # Into the test's own tmp dir. The default is a path relative to the
            # working directory, so leaving it would have every deployment-backed
            # e2e test append run lineage into the repo's ./logs.
            "lineage": {"transport": "file", "file_path": str(tmp_path / "lineage")},
        }
    )
    with TestClient(create_app_from_deployment(deployment)) as client:
        yield client


def workflow_config(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    """An apply-valid draft for the ``workflow_client`` app.

    Differs from the bare-app configs its neighbours use in one way that
    matters: a real deployment has an ``uploads_dir``, so the population
    ``source_path`` is staged through the uploads sandbox and a path outside it
    is rejected before any phase starts. The factory default (``pop.tif``,
    relative) resolves against the working directory and fails that check, so
    the file is placed inside the sandbox here. The stub chain never reads the
    bytes — only the staging is exercised.
    """
    from ghsci.settings import RegionFromBounds
    from ghsci.testing import make_population_source, make_project_config

    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    raster = uploads / "pop.tif"
    if not raster.exists():
        raster.write_bytes(b"stub raster; the loader chain is stubbed out")

    defaults: dict[str, Any] = {
        "name": "Workflow Test",
        "codename": "workflow-test",
        "region": RegionFromBounds(bbox=(0.0, 0.0, 0.2, 0.2)),
        "target_year": 2024,
        "population": make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False}
        ),
    }
    return make_project_config(**{**defaults, **overrides}).model_dump(
        mode="json", by_alias=True
    )


def seed_draft(client: TestClient, project_id: str, config: dict[str, Any]) -> None:
    """Persist ``config`` as the project's draft.

    Workflow creation reads the DRAFT rather than taking a config in the request
    body the way the retired apply endpoint did, and 404s when there is none —
    so this is the first half of every workflow-driving test.
    """
    response = client.put(f"/api/v1/projects/{project_id}/draft", json=config)
    assert response.status_code == 200, response.text


def start_workflow(
    client: TestClient, project_id: str, **body: Any
) -> tuple[int, dict[str, Any]]:
    """``POST /workflow-runs``. Returns ``(status_code, body)`` unasserted, for
    tests about rejection: a conflict, a stale prerequisite, nothing to do."""
    response = client.post(f"/api/v1/projects/{project_id}/workflow-runs", json=body)
    return response.status_code, response.json()


def run_workflow(
    client: TestClient,
    project_id: str,
    *,
    timeout_s: float = 15.0,
    **body: Any,
) -> dict[str, Any]:
    """Start a workflow and block until it is terminal, returning its final state.

    Replaces the retired ``Prefer: wait`` header. Nothing on the workflow API
    blocks: the create call returns 202 the moment the plan is durable, and an
    in-process phase runs on a daemon thread, so a test that asserts on the
    outcome has to poll for it.
    """
    status, created = start_workflow(client, project_id, **body)
    assert status == 202, f"workflow was not accepted ({status}): {created}"
    return wait_for_workflow(client, created["workflow_run_id"], timeout_s=timeout_s)


def wait_for_workflow(
    client: TestClient, workflow_run_id: str, *, timeout_s: float = 15.0
) -> dict[str, Any]:
    """Poll one workflow to a terminal status. Fails naming the last state seen,
    because "timed out" alone cannot distinguish a slow phase from a wedged one."""
    deadline = time.monotonic() + timeout_s
    state: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/workflow-runs/{workflow_run_id}")
        assert response.status_code == 200, response.text
        state = response.json()
        if state["status"] in TERMINAL_WORKFLOW_STATUSES:
            return state
        time.sleep(0.02)
    raise AssertionError(
        f"workflow {workflow_run_id} did not finish within {timeout_s}s; "
        f"last status {state.get('status')!r}, phases "
        f"{[(p['phase_key'], p['status']) for p in state.get('phases', [])]}"
    )


def phase_of(state: dict[str, Any], phase_key: str) -> dict[str, Any]:
    """One phase out of a workflow-state body, by key."""
    for phase in state["phases"]:
        if phase["phase_key"] == phase_key:
            return phase
    raise AssertionError(
        f"no {phase_key!r} phase in {[p['phase_key'] for p in state['phases']]}"
    )
