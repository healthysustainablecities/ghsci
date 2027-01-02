"""The server-owned workflow (ADR 0003), wired onto a production app.

Opens the control plane and composes what runs a project's analysis on it: the
phase registry, the publisher, incident recording for failures outside a task,
the execution engine and its admission policy, the reconcilers, and durable
project and account deletion. Called once by ``create_app_from_deployment``,
after ``create_app`` has built the HTTP surface; a bare ``create_app`` has none
of it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import FastAPI

from ghsci.api.account_deletion import AccountDeletionService
from ghsci.api.deletion_service import DeletionReconciler
from ghsci.api.region_thumbnails import record_region_thumbnail
from ghsci.api.snapshot_comparison import SnapshotComparisons
from ghsci.api.snapshot_rerun import SnapshotReruns
from ghsci.api.workflow_service import cancel_workflow_run, create_workflow_run
from ghsci.auth.key_ring import KeyRing
from ghsci.diagnostics import FailureEnvelopeFactory
from ghsci.launch.run_launcher import should_use_worker
from ghsci.orchestration.resource_budget import ApplyAdmission
from ghsci.orchestration.worker_runner import ExecutionStoppingError
from ghsci.redaction import Redactor
from ghsci.retrying import RetryPolicy, retry_transient
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage import project_lease
from ghsci.storage.duckdb.backend import _resolve_project_path
from ghsci.storage.errors import ProjectDbUnavailableError
from ghsci.storage.ids import ProjectId, ScenarioId
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.incident import IncidentWrite
from ghsci.storage.interfaces.project_config import UnknownProjectError
from ghsci.storage.interfaces.workflow import PhaseOutputRow
from ghsci.storage.manager import StorageManager
from ghsci.storage.project_lifecycle import ProjectLifecycle
from ghsci.storage.sqlite.auth_store import AuthStore

# The composition root's logger name, kept from before this module was split
# out of ``ghsci.api.app`` so operators' log filters keep matching.
_log = logging.getLogger("ghsci.api.app")

# Projects of one account that may have an apply worker at the same time. A
# constant, not a setting: the box has few slots, and one account must not hold
# them all.
_APPLIES_PER_OWNER = 1

_DESCRIBE_POLICY = RetryPolicy(
    max_attempts=3, initial_delay_seconds=0.2, maximum_delay_seconds=1.0
)


def _warn_about_foreign_project_leases(
    deployment: DeploymentConfig, control_plane: Any
) -> None:
    """Report, at boot, any project database owned by a process that is not us.

    Normally there is none: a worker watches a liveness pipe and exits the moment
    its parent dies, so a `uvicorn --reload` restart leaves nothing behind. But
    "normally" is not "always" — a worker mid-syscall can outlive the restart by a
    moment — and this is the one condition that makes a project inexplicably
    refuse to open. Saying so at startup, with the PID, turns a mystery into a
    one-line diagnosis.

    Deliberately does NOT kill the holder. PIDs are recycled, so signalling one we
    only inferred from a lock file risks killing something unrelated; and the
    process either finishes its run (fine) or exits on its liveness pipe (fine).
    """
    # Locks are the whole safety story here, so a filesystem that cannot hold one
    # has to be said out loud. Loud rather than fatal: refusing to boot would strand
    # an operator whose deployment has worked so far, and the risk only bites when
    # two processes contend.
    unsafe = project_lease.network_filesystem_warning(deployment.storage.data_dir)
    if unsafe is not None:
        _log.error(
            "data_dir is on a %s filesystem; DuckDB and flock locking are "
            "unreliable there, so two processes may write one project database. "
            "Move storage to a local disk.",
            unsafe,
            extra={"event": "unsafe_storage_filesystem", "component": "api"},
        )

    try:
        projects = control_plane.project_config.list_projects()
    except Exception:  # noqa: BLE001 - never block startup on a diagnostic
        return
    for record in projects:
        try:
            holder = project_lease.probe(_resolve_project_path(deployment, record.id))
        except Exception:  # noqa: BLE001
            continue
        if holder is None:
            continue
        _log.warning(
            "project %s database is held by another process at startup: %s",
            record.id,
            holder.describe(),
            extra={
                "event": "foreign_project_lease_at_startup",
                "component": "api",
                "retryable": True,
            },
        )


def install_workflow(
    app: FastAPI,
    *,
    deployment: DeploymentConfig,
    manager: StorageManager,
    backend: GlobalBackend,
    auth_store: AuthStore | None,
    link_ring: KeyRing | None,
) -> None:
    """Attach the workflow machinery over the app's control plane to ``app.state``.

    Ends with the deployment preflight and startup recovery, so a process that
    would resume a pinned workflow with a different implementation refuses to
    start instead of serving.
    """

    # ---- Server-owned workflow (ADR 0003) -------------------------------
    #
    # Registered even when the analysis-state service is absent (a test app
    # wired with a bare backend): the route reads it off app.state and would
    # fail clearly, which beats a router that silently is not there.
    from ghsci.code_version import code_version
    from ghsci.launch.run_launcher import LaunchContext
    from ghsci.workflow.engine import WorkflowExecutionEngine
    from ghsci.workflow.freshness import WRITES_FILES, artifact_files
    from ghsci.workflow.launchers import make_launcher
    from ghsci.workflow.phase_thunks import (
        PhaseAlreadyFailedError,
        _config_for,
        data_preparation_thunks,
        indicator_thunks,
        report_thunks,
    )
    from ghsci.workflow.progress import WorkflowProgressBackend
    from ghsci.workflow.provenance import (
        data_preparation_provenance,
        indicator_provenance,
    )
    from ghsci.workflow.publication import PhasePublisher, validate_required_tasks
    from ghsci.workflow.recovery import WorkflowReconciler
    from ghsci.workflow.registry import build_default_registry

    control_plane = app.state.control_plane
    from ghsci.launch.gtfs_link_keys import GtfsLinkKeys

    app.state.gtfs_link_keys = GtfsLinkKeys(link_ring, control_plane.project_secret)
    if deployment.cache.enabled:
        from ghsci.cache.maintenance import enforce_shared_cache_budget

        try:
            pruned = enforce_shared_cache_budget(
                deployment.cache.dir,
                control_plane.cache_catalog,
                max_bytes=deployment.cache.loader_max_bytes,
            )
            if pruned.artifacts_removed:
                logging.getLogger("ghsci.cache").info(
                    "startup cache retention removed %d artifacts (%d -> %d bytes)",
                    pruned.artifacts_removed,
                    pruned.bytes_before,
                    pruned.bytes_after,
                    extra={"event": "cache_retention"},
                )
        except Exception:  # noqa: BLE001 - cache retention is fail-open
            logging.getLogger("ghsci.cache").exception(
                "startup cache retention failed; continuing without pruning"
            )

    def _advance(phase_run_id: str) -> None:
        """Advance the workflow that owns a phase which has just gone terminal."""
        phase = control_plane.workflow.get_phase(phase_run_id)
        if phase is not None:
            app.state.workflow_engine.advance(phase.workflow_run_id)

    # Admission policy lives beside its arithmetic (orchestration/
    # resource_budget.ApplyAdmission); the factory only binds the supervisor.
    admission = ApplyAdmission(
        executor=deployment.executor,
        scratch_root=Path(deployment.storage.data_dir) / "scratch",
        live_count=lambda: app.state.worker_supervisor.live_count(),
        live_scratch_bytes=lambda: tuple(
            int(snapshot["scratch_bytes"])
            for snapshot in app.state.worker_supervisor.snapshots()
        ),
    )

    def _owner_is_busy(project_id: str, launching: frozenset[str]) -> bool:
        """Whether this project's owner already has ``_APPLIES_PER_OWNER`` other
        projects with a worker or a launch in progress.

        Stateless: the owner's projects are read each time, with the ones that
        are hidden (a deletion in progress, a snapshot's re-run) included, since
        their workers count too. Without sign-in there is no owner, so no limit.
        """
        busy = (app.state.worker_supervisor.live_project_ids() | launching) - {
            project_id
        }
        if not busy:
            return False
        projects = control_plane.project_config
        try:
            owner_id = projects.get_project(ProjectId(UUID(project_id))).owner_id
        except UnknownProjectError:
            # Being deleted: its workflow is settled by the deletion, not here.
            return False
        if owner_id is None:
            return False
        mine = {
            str(record.id)
            for record in projects.list_projects_for_owner(owner_id, visible=False)
        }
        return len(busy & mine) >= _APPLIES_PER_OWNER

    def _admit_phase(
        phase_key: str, project_id: str, launching: frozenset[str]
    ) -> bool:
        # A deploy is draining: start nothing. The phase stays pending, and the
        # sweep starts it once the marker is gone — in the next process after a
        # switch, in this one if the deploy gave up. Started, a deploy would stop
        # it seconds later.
        if app.state.maintenance.admission_blocked:
            return False
        # Only a phase that spawns an apply worker spends a slot; the report
        # phase runs here and never waits on other projects' workers.
        if not should_use_worker(deployment, run_kind=phase_key):
            return True
        return admission.available() and not _owner_is_busy(project_id, launching)

    def _admit_reason(
        _phase_key: str, project_id: str, launching: frozenset[str]
    ) -> str:
        if app.state.maintenance.admission_blocked:
            return "the server is installing an update; this step starts right after"
        if admission.available() and _owner_is_busy(project_id, launching):
            return (
                "another of your projects is running on the server; "
                "this one starts when it finishes"
            )
        return admission.reason()

    # Every phase is wired, so a `required` workflow runs the whole chain
    # server-side. Availability is what the engine reads; the real work is in
    # the thunks below.
    def _validate_phase_output(*, phase: Any, **_: Any) -> dict[str, Any]:
        # The gate itself lives beside the publisher so it is testable and
        # reusable; this closure only binds the control plane.
        return validate_required_tasks(control_plane.workflow, phase)

    _wired = {
        "output_validator": _validate_phase_output,
    }
    registry = build_default_registry(
        data_preparation=dict(_wired),
        indicator_computation=dict(_wired),
        # a project may configure no reports: the phase then renders none
        report_generation=dict(
            _wired,
            output_validator=lambda *, phase, **_: validate_required_tasks(
                control_plane.workflow, phase, allow_empty=True
            ),
        ),
    )
    app.state.phase_registry = registry

    def _project_backend(project_id: str) -> Any:
        # Resolved per call rather than cached: the data-preparation subprocess
        # takes the project's exclusive writer lock, so a handle held across a
        # phase would be the wrong one by the time publication needs it.
        return backend.open_project_backend(ProjectId(UUID(project_id)))

    publisher = PhasePublisher(
        workflows=control_plane.workflow,
        outputs=control_plane.phase_output,
        registry=registry,
        unit_of_work=control_plane.unit_of_work,
        # The marker lives in the project's own database, because that is where
        # the analytical state it attests to lives.
        markers_for=lambda project_id: _project_backend(project_id).phase_output_marker,
    )

    phase_failures = FailureEnvelopeFactory(
        redactor=Redactor(deployment.storage.data_dir),
        runtime_manifest=dict,
    )
    """Publication and launch failures need an incident like any other failure.

    Task failures record one through ``WorkflowProgressBackend``; publication
    ran outside that path and recorded nothing, so a workflow could fail with
    ``incident_count: 0`` and the failure UI — ``GET /runs/{id}/diagnostics``,
    the one surface built to explain a failure to a non-developer — had nothing
    at all to show. Observed for real: a 36-minute run whose data preparation
    succeeded reported only "failed", with the cause visible solely in the
    server log.
    """

    def _publish_phase(workflow: Any, phase: Any) -> None:
        """Publish one succeeded phase.

        The fingerprint is the one stamped when the workflow was planned. A
        phase that somehow has none publishes an empty string rather than
        nothing — a published output with no fingerprint compares unequal to
        every desired one, so the next run recomputes it, which is the safe
        direction to be wrong in.

        A phase that writes values on the grid also records their files, read from
        the project's database as the marker is written to it: freshness then
        checks them without that database. Beside them goes what they were made
        from (``workflow.provenance``).
        """

        implementation = registry.get(phase.phase_key, version=phase.phase_version)
        assert implementation.output_validator is not None
        validation = implementation.output_validator(workflow=workflow, phase=phase)
        try:
            manifest = None
            upstream: PhaseOutputRow | None = None
            describe: Callable[[], dict[str, Any]]
            if phase.phase_key in WRITES_FILES:
                project_id = ProjectId(UUID(workflow.project_id))
                project = _project_backend(workflow.project_id)
                if phase.phase_key == "data_preparation":
                    files = project.grid_layers.files()
                    previous = control_plane.phase_output.get_current(
                        workflow.project_id, "", "data_preparation"
                    )
                    before = previous and control_plane.phase_output.get_output(
                        previous.current_output_id
                    )
                    describe = partial(
                        data_preparation_provenance,
                        project,
                        phase=phase,
                        # a loader's task is named "<provider>.<role>.<steps>"
                        unfinished={
                            task.node_ref.rsplit(".", 2)[-2]
                            for task in control_plane.workflow.list_tasks(phase.id)
                            if task.status != "succeeded"
                        },
                        earlier=((before and before.artifact_manifest_json) or {}).get(
                            "provenance"
                        ),
                        pins_for=partial(
                            control_plane.cache_catalog.list_project_sources,
                            workflow.project_id,
                        ),
                    )
                else:
                    # Those of the travel mode the run was of: another mode's lost
                    # file comes back only with a run of that mode.
                    config = _config_for(control_plane, workflow, project_id)
                    result_sets = list(
                        project.indicator_result.current_succeeded_sets_by_slug(
                            network_mode=config.street_network.profile,
                            scenario_id=ScenarioId(UUID(workflow.scenario_id))
                            if workflow.scenario_id
                            else None,
                        ).values()
                    )
                    files = project.grid_layers.result_files(result_sets)
                    # The data current as the run started: another run may have
                    # prepared them again since.
                    if phase.started_at is not None:
                        upstream = control_plane.phase_output.output_at(
                            workflow.project_id,
                            "",
                            "data_preparation",
                            at=phase.started_at,
                        )
                    describe = partial(
                        indicator_provenance, result_sets, data_preparation=upstream
                    )
                manifest = artifact_files(
                    files, ProjectLifecycle(deployment).artifacts_dir(project_id)
                )
                try:
                    # Once published it is never written again, so a dropped
                    # connection is tried again here, and a project still locked is
                    # left to the engine, which waits for it.
                    manifest["provenance"] = retry_transient(
                        describe, policy=_DESCRIBE_POLICY, retry_on=Exception
                    )
                except ProjectDbUnavailableError:
                    raise
                except Exception:  # noqa: BLE001 - results are not lost to their record
                    logging.getLogger("ghsci.workflow.provenance").exception(
                        "phase %s of project %s is published without its provenance",
                        phase.id,
                        workflow.project_id,
                    )
            output = publisher.publish(
                phase,
                project_id=workflow.project_id,
                scenario_id=workflow.scenario_id,
                scenario_key=workflow.scenario_key,
                input_fingerprint=phase.desired_input_fingerprint or "",
                upstream_output_ids=[upstream.id] if upstream is not None else None,
                artifact_manifest=manifest,
                validation_result=validation,
                invalidates=list(
                    registry.pinned_descendants(
                        workflow.workflow_definition_json, phase.phase_key
                    )
                ),
            )
        except Exception as exc:
            # Recorded here rather than in the engine: this is where the project
            # id lives, and the engine deliberately knows nothing about opening
            # project databases. Re-raised unchanged — the engine still decides
            # whether the failure is deferrable, retryable or terminal.
            _record_phase_incident(
                workflow, phase, exc, operation=f"publish:{phase.phase_key}"
            )
            raise
        if phase.phase_key == "data_preparation":
            # The project's card shows the study area this preparation wrote.
            # A convenience: it never fails the publication it follows.
            try:
                record_region_thumbnail(
                    control_plane, _project_backend(workflow.project_id), output.id
                )
            except Exception:  # noqa: BLE001 - the card falls back to a placeholder
                logging.getLogger("ghsci.api.region_thumbnails").exception(
                    "could not draw the region thumbnail of project %s",
                    workflow.project_id,
                )

    def _recording_launch_failures(launch: Any) -> Any:
        """The engine's launcher, recording an incident for a phase refused at
        launch: a configuration the resolver rejects before any worker starts
        (a map projection in degrees, say) otherwise failed the phase with
        nothing for the failure screen to show. Re-raised unchanged; the engine
        still fails the phase."""

        def _launch(request: Any) -> None:
            try:
                launch(request)
            except (PhaseAlreadyFailedError, ExecutionStoppingError):
                # A relaunch refused because a task already failed: that task's
                # incident is the cause, and a run-scoped one would outrank it.
                # An API that is stopping failed nothing: the phase runs later.
                raise
            except Exception as exc:
                _record_phase_incident(
                    request.workflow,
                    request.phase,
                    exc,
                    operation=f"launch:{request.phase.phase_key}",
                )
                raise

        return _launch

    def _record_phase_incident(
        workflow: Any, phase: Any, exc: Exception, *, operation: str
    ) -> None:
        """Persist one incident for a failed publication or launch. Never raises.

        A failure while recording a failure must not replace the original, so
        this swallows its own errors and leaves the real exception to propagate.
        """
        try:
            envelope = phase_failures.from_exception(
                exc,
                component="workflow",
                operation=operation,
                diagnostic_context={
                    "workflow_run_id": workflow.id,
                    "phase_run_id": phase.id,
                    "phase_key": phase.phase_key,
                },
            )
            control_plane.incident.record(
                IncidentWrite.from_envelope(
                    envelope,
                    project_id=workflow.project_id,
                    code_version=code_version(),
                    run_id=phase.id,
                )
            )
        except Exception:
            _log.exception("failed to record a phase incident")

    app.state.workflow_engine = WorkflowExecutionEngine(
        workflows=control_plane.workflow,
        registry=registry,
        launch=_recording_launch_failures(
            make_launcher(
                context=LaunchContext.from_app_state(app.state),
                backend=manager.open_global_backend(),
                principal_for=lambda project_id: (
                    control_plane.project_config.get_project(project_id).owner_id
                ),
                progress_for=lambda workflow, phase, use_worker: (
                    WorkflowProgressBackend(
                        workflows=control_plane.workflow,
                        phase=phase,
                        project_id=workflow.project_id,
                        config_snapshot_id=workflow.config_snapshot_id,
                        code_version=code_version(),
                        incidents=control_plane.incident,
                        on_phase_terminal=_advance,
                        # A subprocess still holds the project database when it reports
                        # terminal; the supervisor fires this once it has exited.
                        advance_on_terminal=not use_worker,
                    )
                ),
                thunks_for={
                    "data_preparation": data_preparation_thunks(
                        plane=control_plane,
                        on_phase_terminal=_advance,
                        link_keys=app.state.gtfs_link_keys,
                    ),
                    "indicator_computation": indicator_thunks(
                        plane=control_plane, on_phase_terminal=_advance
                    ),
                    "report_generation": report_thunks(
                        plane=control_plane, on_phase_terminal=_advance
                    ),
                },
            )
        ),
        boot_id=app.state.process_boot_id,
        outputs=control_plane.phase_output,
        publish=_publish_phase,
        admit=_admit_phase,
        admit_reason=_admit_reason,
    )

    def _project_db_owned_elsewhere(project_id: str) -> bool:
        """Whether some other process owns this project's database right now.

        Read from the advisory lease, so it sees an apply worker that outlived a
        previous API process — which the in-memory supervisor cannot, and which is
        exactly the case that used to burn relaunch attempts against a project
        that was busy rather than abandoned.
        """
        try:
            return project_lease.owned_elsewhere(
                _resolve_project_path(deployment, ProjectId(UUID(project_id)))
            )
        except Exception:  # noqa: BLE001 - a probe must never break the sweep
            return False

    maintenance = app.state.maintenance_backend
    lifecycle = ProjectLifecycle(deployment)
    app.state.snapshot_reruns = SnapshotReruns(
        plane=control_plane,
        deletions=app.state.deletion_service,
        artifacts_dir=lifecycle.artifacts_dir,
        open_project_backend=backend.open_project_backend,
        create_run=partial(
            create_workflow_run,
            anchor=maintenance.project_anchor,
            plane=control_plane,
            registry=registry,
            engine=app.state.workflow_engine,
            deployment=deployment,
            lifecycle=lifecycle,
        ),
        cancel_run=partial(
            cancel_workflow_run,
            plane=control_plane,
            engine=app.state.workflow_engine,
            supervisor=app.state.worker_supervisor,
            event_bus=app.state.event_bus,
        ),
    )
    app.state.snapshot_comparisons = SnapshotComparisons(app.state.snapshot_reruns)
    app.state.workflow_reconciler = WorkflowReconciler(
        workflows=control_plane.workflow,
        engine=app.state.workflow_engine,
        publisher=publisher,
        boot_id=app.state.process_boot_id,
        is_project_busy=_project_db_owned_elsewhere,
    )
    # Account deletion delegates project work to the service above rather than
    # reimplementing a stage order that is already load-bearing.
    app.state.account_deletion_service = (
        AccountDeletionService(
            backend=backend,
            control_plane=control_plane,
            auth_store=auth_store,
            deployment=deployment,
            projects=app.state.deletion_service,
        )
        if auth_store is not None
        else None
    )
    # ONE runner, two operation kinds. PR 4 extends it rather than forking a
    # second lifespan task: one claim, backoff and stale-recovery
    # implementation instead of two near-identical ones across two databases.
    app.state.deletion_reconciler = DeletionReconciler(
        projects=app.state.deletion_service,
        ledger=control_plane.project_deletion,
        boot_id=app.state.process_boot_id,
        accounts=app.state.account_deletion_service,
        auth_store=auth_store,
    )
    _warn_about_foreign_project_leases(deployment, control_plane)
    # Deployment preflight: never resume a pinned workflow with a different
    # implementation. Keeping the service unready is safer than silently
    # changing semantics halfway through a durable request.
    for active in control_plane.workflow.list_non_terminal_workflows():
        registry.assert_can_resume(active.workflow_definition_json)
    # Recover work a previous process abandoned, before serving anything. An
    # interrupted phase whose attempts remain is requeued, not failed — the
    # blanket sweep this replaces destroyed in-flight work on every restart.
    #
    # Gated by `reconcile_orphaned_at_startup` (ADR D20): startup recovery assumes everything non-terminal
    # belongs to a dead process, which is only true with one API process.
    # A second worker booting would reset a phase the first is executing and
    # spawn a second writer against the same project database.
    if deployment.executor.reconcile_orphaned_at_startup:
        app.state.workflow_reconciler.on_startup()
    else:
        unresolved = control_plane.workflow.list_non_terminal_workflows()
        if unresolved:
            logging.getLogger("ghsci.workflow.recovery").warning(
                "startup reconciliation disabled; %d non-terminal workflows "
                "await the periodic sweep or a reconciling process",
                len(unresolved),
            )
