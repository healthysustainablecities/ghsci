"""Ephemeral workflow control plane for app-level tests.

``create_app`` takes the control plane as a required input; tests pass an
ephemeral SQLite one from :func:`make_control_plane`. ``attach_workflow_plane``
adds what production's workflow wiring adds over it — a stub-implemented phase
registry — for test apps that serve /analysis/state, /layers or /indicators.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from ghsci.storage.sqlite.backend import SqliteControlPlane


def _impl() -> dict[str, Any]:
    return {
        "output_validator": lambda **kwargs: None,
    }


def make_control_plane(tmp_path: Path) -> SqliteControlPlane:
    """An ephemeral control plane under ``tmp_path``."""
    return SqliteControlPlane(tmp_path / "control.sqlite")


def attach_workflow_plane(app: Any) -> Any:
    """Add the phase registry over the app's own plane."""
    from ghsci.workflow.registry import build_default_registry

    app.state.phase_registry = build_default_registry(
        data_preparation=_impl(), indicator_computation=_impl()
    )
    return app


def open_running_data_preparation(plane: Any, project_id: Any) -> Any:
    """A running workflow with a running data-preparation phase — what
    ``executing_phase`` finds; registering the PHASE id with the supervisor is
    what flips ``project_db_locked`` to True."""
    return open_running_phase(plane, project_id, "data_preparation")


def open_running_phase(plane: Any, project_id: Any, phase_key: str) -> Any:
    """A running workflow whose ``phase_key`` phase is the one executing."""
    from datetime import UTC, datetime
    from uuid import uuid4

    from ghsci.storage.interfaces.workflow import PhaseRunRow, WorkflowRunRow

    now = datetime.now(UTC)
    register_project(plane, project_id)
    workflow = plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=str(project_id),
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase=phase_key,
            recompute_policy="if_changed",
            stop_after_phase=False,
            status="running",
            config_snapshot_id=None,
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="t",
            code_version="t",
            trace_context=None,
            created_at=now,
        )
    )
    phase = PhaseRunRow(
        id=str(uuid4()),
        workflow_run_id=workflow.id,
        phase_key=phase_key,
        phase_version=1,
        position=100 if phase_key == "data_preparation" else 200,
        status="running",
        created_at=now,
    )
    plane.workflow.create_phases([phase])
    return phase


__all__ = [
    "attach_workflow_plane",
    "make_control_plane",
    "open_running_data_preparation",
    "open_running_phase",
]


NOW = datetime(2026, 8, 9, 12, 0, tzinfo=UTC)


def seed_completed_workflow(
    plane: Any, project_id: str, *, reuse: bool = False, stale: bool = False
) -> dict[str, str]:
    """One project's COMPLETED workflow graph — the rows a used deployment holds
    and a fresh fixture does not: a snapshot, a succeeded workflow with two
    phase runs, a task run, a phase output and the phase state pointing at it.
    ``reuse`` makes the second phase run point at the first phase's output (the
    RESTRICT cycle); ``stale`` also marks the phase state stale by that output
    (the CHECK-paired pointer pair). Both are ordinary on a project that ran
    more than once, and both broke the deployment's factory reset on
    2026-09-09."""
    con = plane._con  # noqa: SLF001 - seeding below the repository API on purpose
    ts = NOW.isoformat()
    ids = {
        "snapshot": str(uuid4()),
        "workflow": str(uuid4()),
        "phase_a": str(uuid4()),
        "phase_b": str(uuid4()),
        "output": str(uuid4()),
        "task": str(uuid4()),
    }

    con.execute(
        "INSERT INTO project_config_snapshot (id, project_id, config_version, "
        "config_hash, config_json, resolved_sources_json, source, code_version, "
        "created_by, created_at) VALUES (?, ?, 1, 'h', '{}', '{}', 'api', 'v1', "
        "'tester', ?)",
        (ids["snapshot"], project_id, ts),
    )
    con.execute(
        "INSERT INTO workflow_runs (id, project_id, scenario_id, scenario_key, "
        "scope, start_phase, target_phase, recompute_policy, stop_after_phase, "
        "status, config_snapshot_id, workflow_definition_json, "
        "workflow_definition_hash, idempotency_key, request_fingerprint, "
        "created_by, code_version, trace_context, created_at) "
        "VALUES (?, ?, NULL, '', 'required', NULL, 'indicator_computation', "
        "'if_changed', 0, 'succeeded', ?, '{}', 'h', NULL, NULL, 'tester', "
        "'v1', NULL, ?)",
        (ids["workflow"], project_id, ids["snapshot"], ts),
    )
    for key, phase_id, position in (
        ("data_preparation", ids["phase_a"], 100),
        ("indicator_computation", ids["phase_b"], 200),
    ):
        con.execute(
            "INSERT INTO phase_runs (id, workflow_run_id, phase_key, phase_version, "
            "position, status, created_at) VALUES (?, ?, ?, 1, ?, 'succeeded', ?)",
            (phase_id, ids["workflow"], key, position, ts),
        )
    con.execute(
        "INSERT INTO task_runs (id, phase_run_id, task_key, task_kind, node_ref, "
        "required, status, created_at) "
        "VALUES (?, ?, 'k', 'loader', 'n', 1, 'succeeded', ?)",
        (ids["task"], ids["phase_a"], ts),
    )
    con.execute(
        "INSERT INTO phase_outputs (id, project_id, scenario_id, scenario_key, "
        "phase_key, phase_version, generation, phase_run_id, input_fingerprint, "
        "upstream_output_ids_json, created_at) "
        "VALUES (?, ?, NULL, '', 'data_preparation', 1, 1, ?, 'fp', '[]', ?)",
        (ids["output"], project_id, ids["phase_a"], ts),
    )
    con.execute(
        "INSERT INTO project_phase_state (project_id, scenario_key, phase_key, "
        "current_output_id, generation, input_fingerprint, updated_at) "
        "VALUES (?, '', 'data_preparation', ?, 1, 'fp', ?)",
        (project_id, ids["output"], ts),
    )
    if reuse:
        # The cycle. A later phase run records that it reused the earlier
        # phase's output rather than recomputing it.
        con.execute(
            "UPDATE phase_runs SET reused_output_id = ? WHERE id = ?",
            (ids["output"], ids["phase_b"]),
        )
    if stale:
        con.execute(
            "UPDATE project_phase_state SET stale_since = ?, "
            "invalidated_by_output_id = ?, invalidation_reason = 'upstream' "
            "WHERE project_id = ?",
            (ts, ids["output"], project_id),
        )
    con.commit()
    return ids


def publish_data_preparation(
    plane: Any,
    project_id: str,
    *,
    workflow_status: str = "succeeded",
    config_snapshot_id: str | None = None,
    generation: int = 1,
    phase_run_id: str | None = None,
    warning_count: int = 0,
    provenance: dict[str, Any] | None = None,
    phase_key: str = "data_preparation",
    created_at: datetime = NOW,
) -> str:
    """A data-preparation output (or ``phase_key``'s) published for ``project_id`` (current in
    ``project_phase_state``), under a workflow left in ``workflow_status`` that
    built ``config_snapshot_id``; its output id. ``phase_run_id``: the phase's id,
    which keys the generation's artifacts (a fresh one by default).
    ``warning_count``: the optional steps it left out. ``provenance``: the record of
    what it read."""
    from ghsci.storage.ids import ProjectId
    from ghsci.storage.interfaces.workflow import (
        PhaseOutputRow,
        PhaseRunRow,
        WorkflowRunRow,
    )

    register_project(plane, ProjectId(project_id))
    workflow = plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=project_id,
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase=phase_key,
            recompute_policy="if_changed",
            stop_after_phase=False,
            status=workflow_status,
            config_snapshot_id=config_snapshot_id,
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="t",
            code_version="t",
            trace_context=None,
            created_at=NOW,
        )
    )
    phase = PhaseRunRow(
        id=phase_run_id or str(uuid4()),
        workflow_run_id=workflow.id,
        phase_key=phase_key,
        phase_version=1,
        position=100,
        status="succeeded",
        warning_count=warning_count,
        created_at=NOW,
    )
    plane.workflow.create_phases([phase])
    output_id = str(uuid4())
    plane.phase_output.publish(
        PhaseOutputRow(
            id=output_id,
            project_id=project_id,
            scenario_id=None,
            scenario_key="",
            phase_key=phase_key,
            phase_version=1,
            generation=generation,
            phase_run_id=phase.id,
            input_fingerprint="fp",
            artifact_manifest_json={"provenance": provenance} if provenance else {},
            created_at=created_at,
        ),
        invalidates=[],
        now=NOW,
    )
    return output_id


def app_over(backend: Any, tmp_path: Path) -> Any:
    """``create_app`` over ``backend`` and an ephemeral plane, with the phase
    registry and an engine that starts nothing: enough to plan a workflow."""
    from types import SimpleNamespace

    from ghsci.api import create_app

    app = attach_workflow_plane(
        create_app(backend, control_plane=make_control_plane(tmp_path))
    )
    app.state.workflow_engine = SimpleNamespace(advance=lambda _workflow_id: None)
    return app


def plane_with_project(
    tmp_path: Path, project_id: Any, *, owner_id: str | None = None
) -> SqliteControlPlane:
    """An ephemeral control plane holding one project — the row every
    project-scoped route reads first."""
    plane = make_control_plane(tmp_path)
    register_project(plane, project_id, owner_id=owner_id)
    return plane


def register_project(
    plane: SqliteControlPlane, project_id: Any, *, owner_id: str | None = None
) -> Any:
    """Create ``project_id`` in ``plane`` unless it exists; return its record.

    An existing project is left as it is: seeding a workflow on a project a
    test already made must not rename it."""
    if plane.project_config.exists_unfiltered(project_id):
        return plane.project_config.get_project(project_id)
    return plane.project_config.save_draft(
        project_id,
        name="Contract",
        # The tail of the id: UUIDv7 heads are timestamps and collide.
        codename=f"contract-{str(project_id)[-12:]}",
        config={},
        create_if_absent=True,
        owner_id=owner_id,
    )
