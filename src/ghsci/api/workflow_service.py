"""The workflow-creation command, as an application service.

Every comparable operation already has one (`deletion_service`,
`transfer_service`, `template_instantiation`); this was the platform's core
command and the only place its rules lived was a ~250-line route handler.
The route keeps what routes own — header parsing, actor resolution, response
shaping, domain→RFC 9457 translation — and this service owns the sequence:

1. validate the requested phase selection against the live registry;
2. read the DRAFT (freshness answers "is what was published still what you
   want", and what the user wants is what they most recently edited);
3. bridge the project row into the control plane (workflow_runs.project_id is
   a real FK to the control plane's own projects table while project identity
   still lives in the DuckDB global tier);
4. derive freshness + the fingerprints publication will be compared against;
5. optionally revalidate the pinned remote OSM identity
   (``check_for_updates``) without mutating project data — an unchanged
   source is a revalidation command, not a new project version, so nothing
   is frozen and ``NothingToDoError`` propagates;
6. freeze the immutable snapshot, then plan + admission-time invalidation in
   ONE control-plane transaction (clients can never observe an accepted rerun
   while still being allowed to serve results that depend on it);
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

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from ghsci.api.analysis_state import compute_fingerprints
from ghsci.code_version import code_version
from ghsci.settings import ProjectConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import UnknownProjectError
from ghsci.storage.interfaces.workflow import ActiveWorkflowExistsError
from ghsci.workflow.creation import (
    NothingToDoError,
    WorkflowRequest,
    create_workflow,
)
from ghsci.workflow.freshness import (
    current_freshness,
    desired_fingerprints,
)

__all__ = ["WorkflowCreated", "create_workflow_run"]


@dataclass(frozen=True)
class WorkflowCreated:
    """The command's outcome: durable rows re-read after engine.advance."""

    workflow: Any
    phases: list[Any]
    freshness: Mapping[str, str]


def create_workflow_run(
    request: WorkflowRequest,
    *,
    backend: Any,
    plane: Any,
    registry: Any,
    engine: Any,
    deployment: Any | None,
) -> WorkflowCreated:
    project_id = request.project_id

    # Phase-selection validity is request-shape validation and stays in
    # the route (structured client error); this service trusts its inputs.

    # The DRAFT, not a snapshot (see module docstring, step 2).
    project_pid = ProjectId(UUID(project_id))
    draft = backend.project_config.get_draft(project_pid)
    if draft is None:
        raise UnknownProjectError(project_id)
    config = ProjectConfig.model_validate(draft)

    # Mirror the project into the control plane (step 3). A bridge, and
    # deliberately one-directional: DuckDB stays the source of truth for
    # project identity until the tier moves, and this only ensures the row
    # the foreign key needs exists. It disappears when projects move, not
    # before — dropping the FK instead would have removed the thing that
    # caught the missing-row failure in the first place.
    identity = backend.project_config.get_project(project_pid)
    plane.project_config.save_draft(
        project_pid,
        name=identity.name,
        codename=identity.codename,
        config=draft,
        create_if_absent=True,
    )
    desired = compute_fingerprints(config)
    freshness = current_freshness(
        registry=registry,
        outputs=plane.phase_output,
        project_id=project_id,
        scenario_key=request.scenario_id or "",
        desired=desired,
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
        changed = _sources_changed(
            project_id=project_id, plane=plane, deployment=deployment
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
    snapshot = backend.project_config.create_snapshot(
        project_pid,
        config,
        source="api",
        code_version=code_version(),
        created_by=request.created_by,
    )
    plane.project_config.mirror_snapshot(snapshot)

    # Planning and admission-time invalidation are one control-plane
    # transaction. Clients can therefore never observe an accepted rerun
    # while still being allowed to serve results that depend on it.
    with plane.unit_of_work():
        workflow, phases = create_workflow(
            replace(
                request,
                config_snapshot_id=str(snapshot.id),
                source_preflight_completed=source_changed,
            ),
            workflows=plane.workflow,
            registry=registry,
            freshness=freshness,
            code_version=code_version(),
            fingerprints=fingerprints,
        )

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

    # After the commit, never inside it (step 7).
    engine.advance(workflow.id)

    # Re-read: advance() has promoted the first phase and moved the
    # workflow to running; the rows captured above are the plan, not the
    # state. Serving them would tell the client its workflow is pending
    # while a phase is already executing — and that is the value a polling
    # client keys off.
    workflow = plane.workflow.get_workflow(workflow.id) or workflow
    phases = plane.workflow.list_phases(workflow.id) or phases
    return WorkflowCreated(workflow=workflow, phases=phases, freshness=freshness)


def _sources_changed(*, project_id: str, plane: Any, deployment: Any) -> bool | None:
    """Ask every loader that can check its upstream cheaply (``source_changed``)
    whether the project's pins are still what it serves, without mutating data.

    ``True`` if any changed; ``None`` when none could tell (no pin, or no loader
    with the check), so normal data preparation is required; else ``False``. A
    pin is advanced only by a successful loader run.
    """
    import ghsci.loaders.builtins  # noqa: F401 - registers the loaders
    from ghsci.loaders.registry import loader_registry

    answers: list[bool | None] = []
    for cls, spec in loader_registry.all_specs():
        check = getattr(cls, "source_changed", None)
        if not callable(check):
            continue
        for pin in plane.cache_catalog.list_project_sources(
            project_id, spec.integration_role
        ):
            answer: bool | None = check(
                pin,
                cache_catalog_path=plane.path,
                cache_enabled=bool(deployment is not None and deployment.cache.enabled),
            )
            if answer:
                return True
            answers.append(answer)
    return False if False in answers else None
