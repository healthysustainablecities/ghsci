"""Driving a workflow over HTTP — shared by the e2e tier and the sweep.

These four helpers were `tests/e2e/conftest.py`-private until the release sweep
needed the same sequence against a real uvicorn instead of a `TestClient`. They
are annotated `httpx.Client` rather than `TestClient` because `TestClient` *is*
an `httpx.Client` subclass — so one signature serves the in-process transport
and a real socket with no adapter layer between them.

`tests/e2e/conftest.py` re-exports all four, so e2e modules keep importing them
from where they always did.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

from ghsci.storage.interfaces.workflow import TERMINAL_WORKFLOW_STATUSES

# How long a test waits for a workflow before calling it wedged. It is a bound,
# not a timing check: a stubbed workflow takes seconds alone, but on the shared CI
# host (ADR 0010: four runners of eight pytest workers on 16 cores, below
# production's CPU weight) the same workflows have run past 15 s. A green run
# never waits this long.
WORKFLOW_WAIT_S = 60.0


def seed_draft(client: httpx.Client, project_id: str, config: dict[str, Any]) -> None:
    """Persist ``config`` as the project's draft.

    Workflow creation reads the DRAFT rather than taking a config in the request
    body the way the retired apply endpoint did, and 404s when there is none —
    so this is the first half of every workflow-driving test.
    """
    response = client.put(
        f"/api/v1/projects/{project_id}/draft?create_if_absent=true", json=config
    )
    assert response.status_code == 200, response.text


def start_workflow(
    client: httpx.Client, project_id: str, **body: Any
) -> tuple[int, dict[str, Any]]:
    """``POST /workflow-runs``. Returns ``(status_code, body)`` unasserted, for
    tests about rejection: a conflict, a stale prerequisite, nothing to do."""
    response = client.post(f"/api/v1/projects/{project_id}/workflow-runs", json=body)
    return response.status_code, response.json()


def wait_for_workflow(
    client: httpx.Client,
    workflow_run_id: str,
    *,
    timeout_s: float = WORKFLOW_WAIT_S,
    poll_interval_s: float = 0.02,
    on_state: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Poll one workflow to a terminal status. Fails naming the last state seen,
    because "timed out" alone cannot distinguish a slow phase from a wedged one.

    ``poll_interval_s`` exists because the two callers want opposite things. An
    e2e test against a stubbed chain finishes in milliseconds and wants the
    default 20 ms. A real city run takes 15-20 minutes, where 20 ms would mean
    ~60,000 round trips through the DB gate — measuring the poller rather than
    the pipeline. The sweep passes 2.0.

    ``on_state`` is called with every polled body, terminal included. It is how
    a caller observes *when* each phase and task changed status without a second
    polling loop: there is no SSE route on the workflow API today, so timing has
    to come off the poll. If one is ever mounted, this callback is the seam that
    absorbs it.
    """
    deadline = time.monotonic() + timeout_s
    state: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/workflow-runs/{workflow_run_id}")
        assert response.status_code == 200, response.text
        state = response.json()
        if on_state is not None:
            on_state(state)
        if state["status"] in TERMINAL_WORKFLOW_STATUSES:
            return state
        time.sleep(poll_interval_s)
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
