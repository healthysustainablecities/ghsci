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
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from ghsci.api.analysis_state import AnalysisStateService
from ghsci.code_version import code_version
from ghsci.domain import RecomputePolicy, SourceUpdateMode
from ghsci.settings import ProjectConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import UnknownProjectError
from ghsci.storage.interfaces.workflow import (
    ActiveWorkflowExistsError,
    WorkflowScope,
)
from ghsci.workflow.creation import (
    NothingToDoError,
    WorkflowRequest,
    create_workflow,
)
from ghsci.workflow.freshness import desired_fingerprints, phase_states
from ghsci.workflow.scope import derive_freshness

__all__ = ["WorkflowCommand", "WorkflowCommandService", "WorkflowCreated"]


@dataclass(frozen=True)
class WorkflowCommand:
    """One validated create-workflow request, HTTP already peeled off."""

    project_id: str
    scope: WorkflowScope
    target_phase: str
    start_phase: str | None
    recompute_policy: RecomputePolicy
    source_update_mode: SourceUpdateMode
    stop_after_phase: bool
    scenario_id: str | None
    idempotency_key: str | None
    request_fingerprint: str
    actor: str
    trace_context: str | None


@dataclass(frozen=True)
class WorkflowCreated:
    """The command's outcome: durable rows re-read after engine.advance."""

    workflow: Any
    phases: list[Any]
    freshness: Mapping[str, str]


class WorkflowCommandService:
    def __init__(
        self,
        *,
        backend: Any,
        plane: Any,
        registry: Any,
        engine: Any,
        deployment: Any | None = None,
    ) -> None:
        self._backend = backend
        self._plane = plane
        self._registry = registry
        self._engine = engine
        self._deployment = deployment

    def create(self, command: WorkflowCommand) -> WorkflowCreated:
        plane = self._plane
        registry = self._registry
        analysis_state = AnalysisStateService(self._backend)
        project_id = command.project_id

        # Phase-selection validity is request-shape validation and stays in
        # the route (structured client error); this service trusts its inputs.

        # The DRAFT, not a snapshot (see module docstring, step 2).
        project_pid = ProjectId(UUID(project_id))
        draft = self._backend.project_config.get_draft(project_pid)
        if draft is None:
            raise UnknownProjectError(project_id)
        config = ProjectConfig.model_validate(draft)

        # Mirror the project into the control plane (step 3). A bridge, and
        # deliberately one-directional: DuckDB stays the source of truth for
        # project identity until the tier moves, and this only ensures the row
        # the foreign key needs exists. It disappears when projects move, not
        # before — dropping the FK instead would have removed the thing that
        # caught the missing-row failure in the first place.
        identity = self._backend.project_config.get_project(project_pid)
        plane.project_config.save_draft(
            project_pid,
            name=identity.name,
            codename=identity.codename,
            config=draft,
            create_if_absent=True,
        )
        desired = analysis_state.compute_fingerprints(config)
        freshness_states = phase_states(
            registry=registry,
            outputs=plane.phase_output,
            project_id=project_id,
            scenario_key=command.scenario_id or "",
            desired=desired,
        )
        freshness = derive_freshness(registry, freshness_states)
        # Stamped onto the phase rows so publication records the fingerprint
        # the phase was planned against — what the next run compares to.
        fingerprints = desired_fingerprints(registry=registry, desired=desired)

        source_changed = False
        if (
            command.source_update_mode == "check_for_updates"
            and freshness.get("data_preparation") == "current"
        ):
            if plane.workflow.find_active_workflow(
                project_id, command.scenario_id or ""
            ):
                raise ActiveWorkflowExistsError(project_id)
            changed = self._remote_osm_source_changed(project_id)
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
        snapshot = self._backend.project_config.create_snapshot(
            project_pid,
            config,
            source="api",
            code_version=code_version(),
            created_by=command.actor,
        )
        plane.project_config.mirror_snapshot(snapshot)

        # Planning and admission-time invalidation are one control-plane
        # transaction. Clients can therefore never observe an accepted rerun
        # while still being allowed to serve results that depend on it.
        with plane.unit_of_work():
            workflow, phases = create_workflow(
                WorkflowRequest(
                    project_id=project_id,
                    scope=command.scope,
                    target_phase=command.target_phase,
                    start_phase=command.start_phase,
                    recompute_policy=command.recompute_policy,
                    source_update_mode=command.source_update_mode,
                    source_preflight_completed=source_changed,
                    stop_after_phase=command.stop_after_phase,
                    scenario_id=command.scenario_id,
                    config_snapshot_id=str(snapshot.id),
                    idempotency_key=command.idempotency_key,
                    request_fingerprint=command.request_fingerprint,
                    created_by=command.actor,
                    trace_context=command.trace_context,
                ),
                workflows=plane.workflow,
                registry=registry,
                freshness=freshness,
                code_version=code_version(),
                fingerprints=fingerprints,
            )

            first = phases[0]
            serving = plane.phase_output.get_current(
                project_id, command.scenario_id or "", first.phase_key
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
                    command.scenario_id or "",
                    phase_key,
                    now=invalidated_at,
                    reason=invalidation_reason,
                    workflow_run_id=workflow.id if same_inputs else None,
                )

        # After the commit, never inside it (step 7).
        self._engine.advance(workflow.id)

        # Re-read: advance() has promoted the first phase and moved the
        # workflow to running; the rows captured above are the plan, not the
        # state. Serving them would tell the client its workflow is pending
        # while a phase is already executing — and that is the value a polling
        # client keys off.
        workflow = plane.workflow.get_workflow(workflow.id) or workflow
        phases = plane.workflow.list_phases(workflow.id) or phases
        return WorkflowCreated(workflow=workflow, phases=phases, freshness=freshness)

    # -- internals ------------------------------------------------------

    def _remote_osm_source_changed(self, project_id: str) -> bool | None:
        """Revalidate the project's pinned OSM identity without mutating data.

        ``None`` means no durable remote pin exists, so normal data
        preparation is required. The pin is advanced only by a successful
        loader run.
        """
        plane = self._plane
        pin = plane.cache_catalog.get_project_source(project_id, "osm")
        if pin is None or pin.provider != "osm_extract":
            return None
        source = plane.cache_catalog.get_source(pin.provider, pin.source_key)
        if source is None:
            return None
        aoi_bbox = source.metadata.get("aoi_bbox")
        if not isinstance(aoi_bbox, list) or len(aoi_bbox) != 4:
            return None

        from ghsci.loaders.builtins.osm import OsmLoader

        resolved = OsmLoader.resolve_source_with_context(
            {
                "aoi_bbox": aoi_bbox,
                "osm_extract_source": source.metadata.get("extract_source", "any"),
            },
            cache_catalog_path=plane.path,
            cache_enabled=bool(
                self._deployment is not None and self._deployment.cache.enabled
            ),
            source_update_mode="check_for_updates",
        )
        return bool(resolved.identity_sha256 != pin.identity_sha256)
