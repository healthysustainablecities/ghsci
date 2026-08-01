"""Per-phase thunk factories.

What ``launch_run`` needs to actually start a phase: a ``build_job`` for the
subprocess path and a ``build_orch`` for the in-process one. The routes build
these inline over request-local state; these build the same things from a
workflow and a phase instead.

The one substantive difference from the routes is what supplies the execution
record. A route opens a run and hands it to ``Orchestrator.prepare``; a phase
run already exists, created by the workflow that planned it, so the orchestrator
is handed :class:`~ghsci.workflow.progress.WorkflowProgressBackend` and its
progress writes land on that phase. Nothing opens a second record.
"""

from __future__ import annotations

from typing import Any

from ghsci.api.run_launcher import LaunchContext
from ghsci.code_version import code_version
from ghsci.indicators import indicator_registry
from ghsci.orchestration.orchestrator import Orchestrator
from ghsci.orchestration.resolver import resolve_indicator_run_args
from ghsci.settings import ProjectConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.workflow import PhaseRunRow, WorkflowRepository
from ghsci.workflow.progress import WorkflowProgressBackend


class NoSchedulableWorkError(RuntimeError):
    """The phase has nothing it can run.

    Raised rather than starting an empty phase: a phase that succeeds having
    computed nothing would publish an output, and its descendants would then
    look current against data that was never produced.
    """


def indicator_thunks(
    *,
    workflows: WorkflowRepository,
    plane_incidents: Any,
    on_phase_terminal: Any,
) -> Any:
    """Build the indicator phase's ``(build_job, build_orch)`` factory.

    In-process, deliberately: the API has to stay able to read the project
    database while indicators compute, which a subprocess holding the exclusive
    writer lock would prevent. ``build_job`` is therefore never called, and
    raising from it is better than returning a job nothing would run.
    """

    def factory(
        *,
        context: LaunchContext,
        backend: Any,
        paths: Any,
        workflow: Any,
        phase: PhaseRunRow,
    ) -> tuple[Any, Any]:
        project_id = ProjectId(_uuid(workflow.project_id))

        def build_job() -> Any:
            raise NoSchedulableWorkError(
                "indicator computation runs in-process; it has no worker job"
            )

        def build_orch() -> tuple[Any, Any]:
            config = _config_for(backend, workflow, project_id)
            project_backend = backend.open_project_backend(project_id)
            project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
            args = resolve_indicator_run_args(config, project_backend)
            if not args.indicator_slugs:
                raise NoSchedulableWorkError(
                    f"no indicators are schedulable for project {project_id}"
                )

            progress = WorkflowProgressBackend(
                workflows=workflows,
                phase=phase,
                project_id=workflow.project_id,
                config_snapshot_id=workflow.config_snapshot_id,
                code_version=code_version(),
                incidents=plane_incidents,
                on_phase_terminal=on_phase_terminal,
            )
            orch = Orchestrator(
                global_backend=progress,
                project_backend=project_backend,
                project_id=project_id,
                config_snapshot_id=_snapshot_id(workflow),
                scratch_dir=paths.scratch_root,
                artifact_dir=paths.artifact_root,
                code_version=code_version(),
                loader_classes=[],
                indicator_slugs=args.indicator_slugs,
                sources={},
                params_by_role={},
                params_by_slug=args.params_by_slug,
                disabled_slugs=set(args.disabled_slugs),
                indicator_max_workers=(
                    context.deployment.executor.indicator_workers
                    if context.deployment
                    else 1
                ),
                network_mode=args.network_mode,
                created_by="workflow",
                trace_context=workflow.trace_context,
                event_bus=context.event_bus,
            )
            # The phase run IS the execution record, so prepare() is given the
            # row the adapter projects rather than one opened here.
            return orch, orch.prepare(run_row=progress.run.get(phase.id))

        return build_job, build_orch

    return factory


def _config_for(backend: Any, workflow: Any, project_id: ProjectId) -> ProjectConfig:
    """The configuration this phase runs against.

    The workflow's pinned snapshot when it has one, the draft otherwise. Pinned
    wins because a phase starting an hour after its workflow must run what the
    workflow recorded, not what the draft has since become — otherwise the
    workflow's own account of what it ran is wrong.
    """

    snapshot_id = workflow.config_snapshot_id
    if snapshot_id is not None:
        snapshot = backend.project_config.get_snapshot(_uuid(snapshot_id))
        return ProjectConfig.model_validate_json(snapshot.config_json)
    draft = backend.project_config.get_draft(project_id)
    return ProjectConfig.model_validate(draft)


def _snapshot_id(workflow: Any) -> Any:
    from uuid import uuid4

    return (
        _uuid(workflow.config_snapshot_id) if workflow.config_snapshot_id else uuid4()
    )


def _uuid(value: Any) -> Any:
    from uuid import UUID

    return value if isinstance(value, UUID) else UUID(str(value))


__all__ = ["NoSchedulableWorkError", "indicator_thunks"]
