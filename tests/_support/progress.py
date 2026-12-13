"""The orchestrator's progress port over an ephemeral control plane.

Production lands run and task progress on a phase run (``WorkflowProgressBackend``);
tests that drive ``Orchestrator`` directly do the same through this.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from uuid import UUID

from ghsci.storage.ids import ProjectId, RunId, TaskId
from ghsci.storage.interfaces.run import RunRow
from ghsci.storage.interfaces.task import TaskRow
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.workflow.progress import WorkflowProgressBackend
from tests._support.workflow_plane import open_running_phase


def plane_progress(
    plane: SqliteControlPlane,
    project_id: ProjectId,
    phase_key: str = "data_preparation",
) -> WorkflowProgressBackend:
    """Open a running workflow whose ``phase_key`` phase is ready for the
    executor to claim, as a launched phase is, and return the adapter the
    orchestrator writes through.

    Each call stands for a new workflow run, so one the project still has open
    is closed first (the plane allows one active workflow per project).
    """

    active = plane.workflow.find_active_workflow(str(project_id), "")
    if active is not None:
        plane.workflow.set_workflow_status(
            active.id, status="succeeded", completed_at=datetime.now(UTC)
        )
    phase = open_running_phase(plane, project_id, phase_key)
    plane.workflow.reset_phase_for_resume(phase.id)
    phase = plane.workflow.get_phase(phase.id) or phase
    return WorkflowProgressBackend(
        workflows=plane.workflow,
        phase=phase,
        project_id=str(project_id),
        config_snapshot_id=None,
        code_version="test",
        incidents=plane.incident,
    )


def phase_tasks(plane: SqliteControlPlane, run_id: RunId) -> list[TaskRow]:
    """The tasks of the phase run ``run_id`` (a run row's id is its phase run's),
    as the orchestrator's progress port reads them back, plus the DAG edges the
    plane persisted (the port's rows carry none)."""

    phase = plane.workflow.get_phase(str(run_id))
    assert phase is not None, f"no phase run {run_id}"
    workflow = plane.workflow.get_workflow(phase.workflow_run_id)
    assert workflow is not None
    tasks = WorkflowProgressBackend(
        workflows=plane.workflow,
        phase=phase,
        project_id=workflow.project_id,
        config_snapshot_id=None,
        code_version="test",
    ).task.list_for_run(run_id)
    upstream: dict[str, list[TaskId]] = defaultdict(list)
    for task, dependency in plane.workflow.list_dependencies(phase.id):
        upstream[task].append(TaskId(UUID(dependency)))
    return [
        t.model_copy(update={"depends_on_task_ids": upstream[str(t.id)]}) for t in tasks
    ]


def run_status(plane: SqliteControlPlane, run: RunRow) -> str:
    """``run``'s status in the executor's vocabulary. The phase has no
    ``partial_success``: optional tasks that failed are warnings on a succeeded
    phase, which is what this reads back as one."""

    phase = plane.workflow.get_phase(str(run.id))
    assert phase is not None, f"no phase run {run.id}"
    if run.status == "succeeded" and phase.warning_count:
        return "partial_success"
    return run.status


__all__ = ["phase_tasks", "plane_progress", "run_status"]
