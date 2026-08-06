"""Ephemeral workflow control plane for app-level tests.

``create_app`` wires no control plane (production attaches the durable one in
``create_app_from_deployment``), but the read model is workflow-authoritative
now, so any test app that serves /analysis/state, /layers or /indicators needs
one. This mirrors the production state wiring with an ephemeral SQLite file
and a stub-implemented registry.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _impl() -> dict[str, Any]:
    return {
        "planner": lambda **kwargs: None,
        "launcher": lambda **kwargs: None,
        "fingerprint": lambda **kwargs: "fp",
        "output_validator": lambda **kwargs: None,
    }


def attach_workflow_plane(app: Any, tmp_path: Path) -> Any:
    from ghsci.storage.sqlite.backend import SqliteControlPlane
    from ghsci.workflow.registry import build_default_registry

    app.state.control_plane = SqliteControlPlane(tmp_path / "control.sqlite")
    app.state.phase_registry = build_default_registry(
        data_preparation=_impl(), indicator_computation=_impl()
    )
    return app


def open_running_data_preparation(plane: Any, project_id: Any) -> Any:
    """A running workflow with a running data-preparation phase — what
    ``executing_phase`` finds; registering the PHASE id with the supervisor is
    what flips ``project_db_locked`` to True."""
    from datetime import UTC, datetime
    from uuid import uuid4

    from ghsci.storage.interfaces.workflow import PhaseRunRow, WorkflowRunRow

    now = datetime.now(UTC)
    plane.project_config.save_draft(
        project_id, name="x", codename="x", config={}, create_if_absent=True
    )
    workflow = plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=str(project_id),
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase="data_preparation",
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
        phase_key="data_preparation",
        phase_version=1,
        position=100,
        status="running",
        created_at=now,
    )
    plane.workflow.create_phases([phase])
    return phase


__all__ = ["attach_workflow_plane", "open_running_data_preparation"]
