"""The workflow-creation command, as an application service.

Every comparable operation already has one (`deletion_service`,
`transfer_service`, `template_instantiation`); this was the platform's core
command and the only place its rules lived was a ~250-line route handler.
The route keeps what routes own — header parsing, actor resolution, response
shaping, domain→RFC 9457 translation — and this service owns the sequence:

1. validate the requested phase selection against the live registry;
2. read the DRAFT (freshness answers "is what was published still what you
   want", and what the user wants is what they most recently edited);
3. derive freshness + the fingerprints publication will be compared against;
4. optionally revalidate the pinned remote OSM identity
   (``check_for_updates``) without mutating project data — an unchanged
   source is a revalidation command, not a new project version, so nothing
   is frozen and ``NothingToDoError`` propagates;
5. freeze the immutable snapshot, then plan + admission-time invalidation in
   ONE control-plane transaction (clients can never observe an accepted rerun
   while still being allowed to serve results that depend on it), refused with
   ``UnknownProjectError`` when a deletion of the project is active (spec D4);
6. ensure the project's anchor (spec D3), so a crash between a project's plane
   write and its anchor heals here. A deletion requested after the commit
   finds the workflow and parks until it ends, so this never races one;
7. start the engine AFTER the commit — a workflow that failed to start is
   still a workflow that exists and reconciliation picks it up; one that
   started before it was durable would be a worker with no record — and
   re-read the rows so the caller serves state, not the plan.

Domain errors (``PrerequisiteStaleError``, ``ActiveWorkflowExistsError``,
``DuplicateIdempotencyKeyError``, ``NothingToDoError``) propagate untranslated:
the domain error knows the phase graph, the HTTP layer knows RFC 9457, and
neither should know both.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from ghsci.api.analysis_state import compute_fingerprints
from ghsci.code_version import code_version
from ghsci.settings.draft import stored_project_config
from ghsci.storage.errors import UnresolvableConfigError
from ghsci.storage.ids import ProjectId, RunId
from ghsci.storage.interfaces.project_anchor import ProjectAnchor
from ghsci.storage.interfaces.project_config import (
    SharedTablesBusyError,
    UnknownProjectError,
)
from ghsci.storage.interfaces.workflow import (
    IN_FLIGHT_PHASE_STATUSES,
    ActiveWorkflowExistsError,
)
from ghsci.storage.project_lifecycle import ProjectLifecycle
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.uploads import source_error_context
from ghsci.workflow.creation import (
    NothingToDoError,
    WorkflowRequest,
    create_workflow,
)
from ghsci.workflow.freshness import (
    current_freshness,
    desired_fingerprints,
)

__all__ = ["WorkflowCreated", "cancel_workflow_run", "create_workflow_run"]


@dataclass(frozen=True)
class WorkflowCreated:
    """The command's outcome: durable rows re-read after engine.advance."""

    workflow: Any
    phases: list[Any]
    freshness: Mapping[str, str]


def create_workflow_run(
    request: WorkflowRequest,
    *,
    anchor: ProjectAnchor,
    plane: SqliteControlPlane,
    registry: Any,
    engine: Any,
    deployment: Any | None,
    lifecycle: ProjectLifecycle | None,
) -> WorkflowCreated:
    project_id = request.project_id

    # Phase-selection validity is request-shape validation and stays in
    # the route (structured client error); this service trusts its inputs.

    # The DRAFT, not a snapshot (see module docstring, step 2).
    project_pid = ProjectId(UUID(project_id))
    draft = plane.project_config.get_draft(project_pid)
    if draft is None:
        raise UnknownProjectError(project_id)
    config = stored_project_config(draft)
    if config.custom_areas is not None and config.own_areas is None:
        # Here and not in the plan: the freshness check reads the plan, and there an
        # unfinished choice changes nothing.
        raise UnresolvableConfigError(
            "custom_areas.path is not set: add the file of your own areas, or "
            "choose to show results by grid cells.",
            context=source_error_context("custom_areas."),
        )

    desired = compute_fingerprints(config)
    freshness = current_freshness(
        registry=registry,
        outputs=plane.phase_output,
        project_id=project_id,
        scenario_key=request.scenario_id or "",
        desired=desired,
        lifecycle=lifecycle,
    )
    # Stamped onto the phase rows so publication records the fingerprint
    # the phase was planned against — what the next run compares to.
    fingerprints = desired_fingerprints(registry=registry, desired=desired)

    source_changed = False
    if (
        request.source_update_mode == "check_for_updates"
        and freshness.get("data_preparation") == "current"
    ):
        if plane.workflow.find_active_workflow(project_id, request.scenario_id or ""):
            raise ActiveWorkflowExistsError(project_id)
        from ghsci.orchestration.resolver.apply_resolution import (
            planned_loader_classes,
        )

        changed = _sources_changed(
            project_id=project_id,
            plane=plane,
            deployment=deployment,
            # the project's own loaders: a heavy one registers only when planned
            loader_classes=planned_loader_classes(config),
        )
        if changed is False:
            # A read/revalidation command whose answer is "nothing to do"
            # — nothing is frozen, nothing is created.
            raise NothingToDoError()
        source_changed = changed is True

    if source_changed:
        # The upstream identity changed even though the previously
        # published output still matches the project settings. Mark data
        # preparation as needing work for this planning decision;
        # publication invalidation is persisted immediately after the
        # workflow row is created below.
        freshness = {**freshness, "data_preparation": "stale"}

    # Freeze only once the request is known to produce a workflow
    # (steps 6-7 in the module docstring).
    snapshot = plane.project_config.create_snapshot(
        project_pid,
        config,
        source="api",
        code_version=code_version(),
        created_by=request.created_by,
    )

    # Planning and admission-time invalidation are one control-plane
    # transaction. Clients can therefore never observe an accepted rerun
    # while still being allowed to serve results that depend on it. The
    # deletion check is in it too: ``get_project`` hides a project whose
    # deletion is active, so one recorded since the draft was read refuses the
    # start, and one requested after this commits finds the workflow and parks
    # (spec D4).
    with plane.unit_of_work():
        record = plane.project_config.get_project(project_pid)
        workflow, phases, created = create_workflow(
            replace(
                request,
                config_snapshot_id=str(snapshot.id),
            ),
            workflows=plane.workflow,
            registry=registry,
            freshness=freshness,
            code_version=code_version(),
            fingerprints=fingerprints,
        )

        # A replay starts nothing, so it puts nothing out of date.
        if created:
            first = phases[0]
            serving = plane.phase_output.get_current(
                project_id, request.scenario_id or "", first.phase_key
            )
            same_inputs = (
                serving is not None
                and serving.stale_since is None
                and first.desired_input_fingerprint is not None
                and serving.input_fingerprint == first.desired_input_fingerprint
                and not source_changed
            )
            invalidation_reason = (
                "upstream_refresh_pending"
                if same_inputs
                else (
                    "upstream_source_changed"
                    if source_changed
                    else "upstream_inputs_changed"
                )
            )
            invalidated_at = datetime.now(UTC)
            for phase_key in registry.descendants(first.phase_key):
                plane.phase_output.invalidate_current(
                    project_id,
                    request.scenario_id or "",
                    phase_key,
                    now=invalidated_at,
                    reason=invalidation_reason,
                    workflow_run_id=workflow.id if same_inputs else None,
                )

    # After the commit, never inside it (steps 6-7).
    try:
        anchor.ensure(record)
    except SharedTablesBusyError:
        # The caller is told the run did not start: left behind, the engine's
        # sweep would start it, on a project with no partitions to write to.
        if created and plane.workflow.request_cancel(workflow.id):
            engine.advance(workflow.id)
        raise
    engine.advance(workflow.id)

    # Re-read: advance() has promoted the first phase and moved the
    # workflow to running; the rows captured above are the plan, not the
    # state. Serving them would tell the client its workflow is pending
    # while a phase is already executing — and that is the value a polling
    # client keys off.
    workflow = plane.workflow.get_workflow(workflow.id) or workflow
    phases = plane.workflow.list_phases(workflow.id) or phases
    return WorkflowCreated(workflow=workflow, phases=phases, freshness=freshness)


def cancel_workflow_run(
    workflow_run_id: str,
    *,
    plane: SqliteControlPlane,
    engine: Any,
    supervisor: Any,
    event_bus: Any,
) -> bool:
    """Ask a workflow to stop. ``False`` when it already has."""
    if not plane.workflow.request_cancel(workflow_run_id):
        return False
    for phase in plane.workflow.list_phases(workflow_run_id):
        if phase.status not in IN_FLIGHT_PHASE_STATUSES:
            continue
        phase_run_id = RunId(UUID(phase.id))
        # Both signals on purpose: the supervisor terminates a subprocess
        # executor, the bus reaches an in-process one.
        supervisor.cancel(phase_run_id)
        event_bus.request_cancel(phase_run_id)
    # Covers cancellation before any phase launched. Active execution observes
    # the signal and calls back after its durable terminal transition.
    engine.advance(workflow_run_id)
    return True


def _sources_changed(
    *,
    project_id: str,
    plane: SqliteControlPlane,
    deployment: Any,
    loader_classes: Iterable[type],
) -> bool | None:
    """Ask each of the project's loaders that can check its upstream cheaply
    (``source_changed``) whether the project's pins are still what it serves,
    without mutating data.

    ``True`` if any changed; ``False`` only when every pinned source answered
    unchanged; otherwise ``None`` (no pin, or a source with no check), so the
    update run itself resolves them. A pin is advanced only by a successful
    loader run.
    """
    answers: list[bool | None] = []
    for cls in loader_classes:
        # a pinned source with no cheap check is unknown: the update run checks it
        check = getattr(cls, "source_changed", None)
        for pin in plane.cache_catalog.list_project_sources(
            project_id,
            cls.__loader_spec__.integration_role,  # type: ignore[attr-defined]
        ):
            answer: bool | None = (
                check(
                    pin,
                    cache_catalog_path=plane.path,
                    cache_enabled=bool(
                        deployment is not None and deployment.cache.enabled
                    ),
                )
                if callable(check)
                else None
            )
            if answer:
                return True
            answers.append(answer)
    return False if answers and None not in answers else None
