"""Tier 3 — workflow creation against a real control plane.

Creation is the only place that may refuse: once a workflow exists the engine
never says no, it advances or records why it stopped. So the refusals are the
interesting part, and they run against the real uniqueness constraints rather
than a fake that would agree with whatever the planner believed.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.interfaces.workflow import (
    ActiveWorkflowExistsError,
    DuplicateIdempotencyKeyError,
)
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.workflow.creation import NothingToDoError, WorkflowRequest, create_workflow
from ghsci.workflow.engine import WorkflowExecutionEngine
from ghsci.workflow.registry import build_default_registry
from ghsci.workflow.scope import PhaseState, PrerequisiteStaleError, derive_freshness

pytestmark = pytest.mark.contract

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)
DATA = "data_preparation"
INDICATORS = "indicator_computation"
REPORTS = "report_generation"


def _impl() -> dict[str, Any]:
    return {
        "output_validator": lambda **kwargs: None,
    }


@pytest.fixture
def registry() -> Any:
    return build_default_registry(
        data_preparation=_impl(), indicator_computation=_impl()
    )


@pytest.fixture
def plane(tmp_path: Path) -> Iterator[SqliteControlPlane]:
    instance = SqliteControlPlane(tmp_path / "global.sqlite")
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def project(plane: SqliteControlPlane) -> str:
    pid = str(uuid4())
    plane.project_config.save_draft(
        pid, name="LP", codename="lp", config={}, create_if_absent=True
    )
    return pid


def _current(key: str) -> PhaseState:
    return PhaseState(
        key=key, available=True, stored_fingerprint="fp", desired_fingerprint="fp"
    )


def _stale(key: str) -> PhaseState:
    return PhaseState(
        key=key, available=True, stored_fingerprint="old", desired_fingerprint="fp"
    )


def _create(
    plane: SqliteControlPlane,
    registry: Any,
    project_id: str,
    *,
    states: dict[str, PhaseState] | None = None,
    **kwargs: Any,
) -> tuple[Any, list[Any]]:
    request = WorkflowRequest(
        project_id=project_id,
        scope=kwargs.pop("scope", "required"),
        target_phase=kwargs.pop("target_phase", INDICATORS),
        **kwargs,
    )
    workflow, phases, _created = create_workflow(
        request,
        workflows=plane.workflow,
        registry=registry,
        freshness=derive_freshness(registry, states or {}),
        code_version="v1",
        now=lambda: NOW,
    )
    return workflow, phases


# --- Planning ---------------------------------------------------------


def test_a_fresh_project_plans_both_phases(
    plane: SqliteControlPlane, registry: Any, project: str
) -> None:
    workflow, phases = _create(plane, registry, project)

    assert workflow.status == "pending"
    assert [(p.phase_key, p.status) for p in phases] == [
        (DATA, "pending"),
        (INDICATORS, "blocked"),  # the engine promotes each in turn
    ]
    # Sparse, so a phase can be inserted later without renumbering the plan.
    assert [p.position for p in phases] == [100, 200]
    # The whole definition is pinned, not just its hash: a resumed workflow has
    # to know which phases it planned.
    assert workflow.workflow_definition_hash == registry.definition_hash()
    keys = [p["key"] for p in workflow.workflow_definition_json["phases"]]
    assert keys == [DATA, INDICATORS, REPORTS]


def test_a_current_project_has_nothing_to_do(
    plane: SqliteControlPlane, registry: Any, project: str
) -> None:
    """Raised rather than returning an empty workflow: a row that never runs
    anything would appear in history as a thing that happened."""
    with pytest.raises(NothingToDoError):
        _create(
            plane,
            registry,
            project,
            states={DATA: _current(DATA), INDICATORS: _current(INDICATORS)},
        )


def test_force_plans_everything_even_when_current(
    plane: SqliteControlPlane, registry: Any, project: str
) -> None:
    _, phases = _create(
        plane,
        registry,
        project,
        recompute_policy="always",
        states={DATA: _current(DATA), INDICATORS: _current(INDICATORS)},
    )

    assert [p.phase_key for p in phases] == [DATA, INDICATORS]


# --- Refusals ---------------------------------------------------------


def test_an_explicit_start_with_a_stale_prerequisite_is_refused(
    plane: SqliteControlPlane, registry: Any, project: str
) -> None:
    """The server never silently broadens the request.

    Running data preparation too might be what the user wants, but deciding
    that for them turns "recompute indicators" into a fifteen-minute run they
    did not ask for.
    """
    with pytest.raises(PrerequisiteStaleError) as caught:
        _create(
            plane,
            registry,
            project,
            scope="phase_only",
            start_phase=INDICATORS,
            target_phase=INDICATORS,
            states={DATA: _stale(DATA)},
        )

    assert caught.value.blocking_phase == DATA
    assert caught.value.recommended_start_phase == DATA


def test_a_second_active_workflow_is_refused(
    plane: SqliteControlPlane, registry: Any, project: str
) -> None:
    _create(plane, registry, project)

    with pytest.raises(ActiveWorkflowExistsError):
        _create(plane, registry, project)


def test_an_identical_retry_returns_the_stored_workflow_and_its_phases(
    plane: SqliteControlPlane, registry: Any, project: str
) -> None:
    """Not the plan just built — the stored phases are the ones execution
    refers to."""
    first, first_phases = _create(
        plane, registry, project, idempotency_key="k-1", request_fingerprint="same"
    )
    second, second_phases = _create(
        plane, registry, project, idempotency_key="k-1", request_fingerprint="same"
    )

    assert second.id == first.id
    assert [p.id for p in second_phases] == [p.id for p in first_phases]


def test_the_same_key_with_a_different_request_is_refused(
    plane: SqliteControlPlane, registry: Any, project: str
) -> None:
    _create(plane, registry, project, idempotency_key="k-1", request_fingerprint="one")

    with pytest.raises(DuplicateIdempotencyKeyError):
        _create(
            plane, registry, project, idempotency_key="k-1", request_fingerprint="two"
        )


# --- Handover to the engine -------------------------------------------


def test_a_created_workflow_is_immediately_advanceable(
    plane: SqliteControlPlane, registry: Any, project: str
) -> None:
    """The whole point of step 2: creation produces something the engine can
    drive with no further setup."""
    started: list[str] = []
    engine = WorkflowExecutionEngine(
        workflows=plane.workflow,
        registry=registry,
        launch=lambda request: started.append(request.phase.phase_key),
        boot_id="boot-1",
        now=lambda: NOW,
    )
    workflow, _ = _create(plane, registry, project)

    engine.advance(workflow.id)

    assert started == [DATA]
    stored = plane.workflow.get_workflow(workflow.id)
    assert stored is not None
    assert stored.status == "running"


@pytest.mark.parametrize("mode", ["check_for_updates", "force_redownload"])
def test_source_update_mode_rides_the_row_but_never_the_plan(
    plane: SqliteControlPlane, registry: Any, project: str, mode: str
) -> None:
    """Source-update intent is execution-only: it reaches the executor via the
    durable row, while phase selection and the
    planning fingerprint stay identical to a non-refresh request — otherwise a
    refresh would permanently change the published fingerprint and every later
    non-refresh run would read stale."""
    workflow, phases = _create(
        plane,
        registry,
        project,
        source_update_mode=mode,
        states={DATA: _stale(DATA), INDICATORS: _stale(INDICATORS)},
    )

    stored = plane.workflow.get_workflow(workflow.id)
    assert stored is not None
    assert stored.source_update_mode == mode
    assert stored.recompute_policy == "if_changed", "source checks do not widen scope"
    baseline_keys = [p.phase_key for p in phases]
    assert baseline_keys == [DATA, INDICATORS]
