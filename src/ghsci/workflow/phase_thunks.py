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

import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from ghsci.code_version import code_version
from ghsci.domain import SourceUpdateMode
from ghsci.indicators import indicator_registry
from ghsci.launch.gtfs_link_keys import GtfsLinkKeys
from ghsci.launch.run_launcher import LaunchContext, owner_id_or_none
from ghsci.orchestration.lineage import LineageEmitter
from ghsci.orchestration.orchestrator import Orchestrator
from ghsci.orchestration.publication import ServingArtifactConfig
from ghsci.orchestration.resolver import resolve_indicator_run_args
from ghsci.settings import ProjectConfig
from ghsci.settings.draft import normalize_draft, project_config_from_stored_json
from ghsci.storage.ids import ProjectId, RunId
from ghsci.storage.interfaces.project_config import UnknownProjectError
from ghsci.storage.interfaces.task import TaskRow
from ghsci.storage.interfaces.workflow import (
    PhaseOutputRepository,
    PhaseOutputRow,
    PhaseRunRow,
    TaskRunRow,
    WorkflowRepository,
)
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.uploads import rewrite_legacy_upload_paths
from ghsci.workflow.progress import WorkflowProgressBackend

_log = logging.getLogger("ghsci.workflow.phase_thunks")


class NoSchedulableWorkError(RuntimeError):
    """The phase has nothing it can run.

    Raised rather than starting an empty phase: a phase that succeeds having
    computed nothing would publish an output, and its descendants would then
    look current against data that was never produced.
    """

    def __init__(self, message: str, *, error_code: str | None = None) -> None:
        super().__init__(message)
        # The incident's subtype (``diagnostics``): it tells the failure screen
        # which setting to send the user to.
        self.context = {"error_code": error_code} if error_code else {}


class PhaseAlreadyFailedError(RuntimeError):
    """A required task of this phase is durably, terminally failed.

    Relaunching would re-execute exhausted work on every boot — the retry
    policy already spent its attempts. The launch fails fast instead; a new
    workflow re-runs the phase with fresh task rows.
    """


class StoredPlanDriftError(RuntimeError):
    """The durable task rows name work this build no longer knows.

    A deployment changed the catalog underneath a pinned, partially-executed
    phase. Refusing is correct: executing a different plan against rows from
    another one merges two planner generations (ADR D5)."""


def indicator_thunks(*, plane: SqliteControlPlane, on_phase_terminal: Any) -> Any:
    """Build the indicator phase's subprocess and test-adapter thunks.

    The plane's legacy-upload catalog (§6.1a) translates a pre-cutover path in
    a pinned snapshot to where the cutover copied it; its current
    data-preparation pointer keys the indicator-phase PMTiles build."""

    workflows = plane.workflow

    def factory(
        *,
        context: LaunchContext,
        backend: Any,
        paths: Any,
        workflow: Any,
        phase: PhaseRunRow,
    ) -> tuple[Any, Any]:
        from ghsci.orchestration.worker_ipc import WorkerJob

        project_id = ProjectId(_uuid(workflow.project_id))
        config = _config_for(plane, workflow, project_id)
        project_backend = backend.open_project_backend(project_id)
        project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
        stored = workflows.list_tasks(phase.id)
        if stored:
            _assert_resumable(stored)
            args = _stored_indicator_args(config, stored)
        else:
            args = resolve_indicator_run_args(config, project_backend)
        if not args.indicator_slugs:
            raise NoSchedulableWorkError(
                f"no indicators are schedulable for project {project_id}",
                error_code="no_schedulable_indicators",
            )
        tiles_generation = _tiles_data_generation(
            workflows, plane.phase_output, workflow
        )

        def build_job() -> Any:
            if context.deployment is None:
                raise NoSchedulableWorkError(
                    "the subprocess path needs a bound deployment to serialize"
                )
            completed = _completed_tasks(workflows, workflow, phase)
            return WorkerJob(
                run_id=_uuid(phase.id),
                workflow_run_id=workflow.id,
                phase_run_id=phase.id,
                run_kind="indicator_computation",
                project_id=project_id,
                config_snapshot_id=_snapshot_id(workflow),
                config_json=config.model_dump_json(),
                deployment_json=context.deployment.model_dump_json(
                    # The worker must receive real secrets (a masked
                    # DSN crashes libpq); see settings.TransportableSecret.
                    context={"reveal_secrets": True}
                ),
                indicator_slugs=list(args.indicator_slugs),
                indicator_params_by_slug=args.params_by_slug,
                disabled_indicator_slugs=list(args.disabled_slugs),
                network_mode=args.network_mode,
                scratch_dir=str(paths.scratch_root),
                data_dir=str(paths.data_root) if paths.data_root else None,
                artifact_dir=str(paths.artifact_root),
                cache_dir=str(paths.cache_root),
                cache_catalog_path=(
                    str(paths.cache_catalog_path)
                    if paths.cache_catalog_path is not None
                    else None
                ),
                completed_task_keys=sorted(t.node_ref for t in completed),
                completed_tasks=completed,
                failed_indicators=_failed_indicators(stored),
                source_update_mode=workflow.source_update_mode,
                code_version=code_version(),
                created_by="workflow",
                trace_context=workflow.trace_context,
                pmtiles_data_generation=tiles_generation,
            )

        def build_orch() -> Any:
            progress = WorkflowProgressBackend(
                workflows=workflows,
                phase=phase,
                project_id=workflow.project_id,
                config_snapshot_id=workflow.config_snapshot_id,
                code_version=code_version(),
                incidents=plane.incident,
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
                # The project's science version rides beside network_mode on
                # every path that runs indicators (the subprocess worker
                # threads it through its phases dict; this is the in-process
                # workflow twin). Ingest phases carry no indicators and do
                # not need it.
                methodology=getattr(config, "methodology", "legacy_v0"),
                created_by="workflow",
                trace_context=workflow.trace_context,
                event_bus=context.event_bus,
                lineage_emitter=_lineage_emitter(context),
                completed_task_keys=_completed_keys(workflows, phase),
                failed_indicators=_failed_indicators(stored),
                serving=ServingArtifactConfig.from_spatial_serving(
                    (
                        context.deployment.spatial_serving
                        if context.deployment is not None
                        else None
                    ),
                    data_generation=tiles_generation,
                ),
            )
            # The phase run IS the execution record, so prepare() is given the
            # row the adapter projects rather than one opened here.
            orch.prepare(run_row=progress.run.get(RunId(_uuid(phase.id))))
            return orch

        return build_job, build_orch

    return factory


def report_thunks(*, plane: SqliteControlPlane, on_phase_terminal: Any) -> Any:
    """Build the report phase's thunks. It runs in the API process (it reads a
    snapshot and starts its own render subprocesses), so ``build_job`` refuses
    and ``build_orch`` returns the runner (``reports.phase.ReportPhase``)."""

    workflows = plane.workflow

    def factory(
        *,
        context: LaunchContext,
        backend: Any,
        paths: Any,
        workflow: Any,
        phase: PhaseRunRow,
    ) -> tuple[Any, Any]:
        from ghsci.diagnostics import FailureEnvelopeFactory
        from ghsci.redaction import Redactor
        from ghsci.reports.phase import ReportPhase
        from ghsci.workflow.provenance import provenance_reference

        project_id = ProjectId(_uuid(workflow.project_id))
        config = _config_for(plane, workflow, project_id)
        stored = workflows.list_tasks(phase.id)
        if stored:
            _assert_resumable(stored)
        generation = _tiles_data_generation(workflows, plane.phase_output, workflow)
        if generation is None:
            raise NoSchedulableWorkError(
                f"project {project_id} has no published map to report on",
                error_code="report_without_map",
            )
        project_backend = backend.open_project_backend(project_id)
        deployment = context.deployment
        results = plane.phase_output.get_current(
            str(workflow.project_id), "", "indicator_computation"
        )
        computed = (
            plane.phase_output.get_output(results.current_output_id)
            if results is not None
            else None
        )
        made_from = provenance_reference(computed)
        # The data those results were computed from, not the newest there is.
        prepared = _provenance(computed).get("data_preparation")
        inputs = _provenance(
            plane.phase_output.get_output(prepared["phase_output_id"])
            if prepared
            else None
        )

        def build_job() -> Any:
            raise NoSchedulableWorkError("the report phase runs in the API process")

        def build_orch() -> Any:
            progress = WorkflowProgressBackend(
                workflows=workflows,
                phase=phase,
                project_id=workflow.project_id,
                config_snapshot_id=workflow.config_snapshot_id,
                code_version=code_version(),
                incidents=plane.incident,
                on_phase_terminal=on_phase_terminal,
            )
            run_id = RunId(_uuid(phase.id))

            def forget_cancellation() -> None:
                if context.event_bus is not None:
                    context.event_bus.clear_cancellation(run_id)

            runner = ReportPhase(
                progress=progress,
                project_backend=project_backend,
                project=config,
                phase_run_id=phase.id,
                config_snapshot_id=workflow.config_snapshot_id,
                data_generation=generation,
                artifact_root=paths.artifact_root,
                settings=deployment.reporting if deployment is not None else None,
                local_paths=_sandboxed_reader(paths),
                snapshot_retention=(
                    deployment.spatial_serving.snapshot_retention
                    if deployment is not None
                    else 2
                ),
                is_cancelled=lambda: (
                    context.event_bus is not None
                    and context.event_bus.is_cancelled(run_id)
                ),
                forget_cancellation=forget_cancellation,
                envelopes=FailureEnvelopeFactory(
                    redactor=Redactor(paths.scratch_root), runtime_manifest=dict
                ),
                lineage=_phase_lineage(context, workflow, project_id, run_id),
                provenance=made_from,
                inputs=inputs or None,
            )
            runner.prepare()
            return runner

        return build_job, build_orch

    return factory


def _provenance(output: PhaseOutputRow | None) -> dict[str, Any]:
    """The record of what ``output`` was made from; empty when it has none."""
    manifest = output.artifact_manifest_json if output is not None else None
    return (manifest or {}).get("provenance") or {}


def _sandboxed_reader(paths: Any) -> Any:
    """Opens a reader of configured files: a shipped example asset as it is,
    anything else staged through the owner's uploads sandbox (no symlinks, size
    capped, copied before it is read), as data preparation stages its sources.
    The copies live in a directory of their own, removed when the reader closes."""
    import tempfile
    from contextlib import contextmanager

    from ghsci.bundled_data import (
        example_asset_paths,
        is_package_locator,
        resolve_source_locator,
    )
    from ghsci.uploads import ensure_single_file_vector_upload, stage_source_file

    @contextmanager
    def reader() -> Iterator[Callable[[str, str], str]]:
        if paths.staging_dir is not None:
            Path(paths.staging_dir).mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix="report-", dir=paths.staging_dir
        ) as staging:

            def local_path(path: str, field: str) -> str:
                if is_package_locator(path):
                    return str(resolve_source_locator(path))
                if paths.uploads_dir is None or paths.staging_dir is None:
                    raise NoSchedulableWorkError(
                        f"{field}: no uploads directory to read {path!r} from"
                    )
                if field.startswith("reporting.boundary_layers."):
                    ensure_single_file_vector_upload(path, field_label=field)
                staged, _ = stage_source_file(
                    path,
                    uploads_dir=paths.uploads_dir,
                    staging_dir=staging,
                    max_size_bytes=paths.uploads_max_size_bytes,
                    field_label=field,
                    extra_allowed_paths=example_asset_paths(),
                )
                return staged

            yield local_path

    return reader


def _phase_lineage(
    context: LaunchContext, workflow: Any, project_id: Any, run_id: Any
) -> Any:
    """An OpenLineage run event per state of a phase that has no orchestrator
    to emit them (``START``, then its terminal status)."""
    from openlineage.client.run import RunState

    from ghsci._code_identity import software_versions
    from ghsci.orchestration.lineage import event_type_for_status, make_run_event

    def emit(status: str) -> None:
        emitter = _lineage_emitter(context)
        if emitter is None:
            return
        try:
            emitter.emit(
                make_run_event(
                    event_type=RunState.START
                    if status == "START"
                    else event_type_for_status(status),  # type: ignore[arg-type]
                    run_id=run_id,
                    project_id=project_id,
                    config_snapshot_id=_snapshot_id(workflow),
                    scenario_id=None,
                    code_version=code_version(),
                    trace_context=workflow.trace_context,
                    job="report_generation",
                    software=software_versions(),
                )
            )
        except Exception:  # noqa: BLE001 - lineage never fails the phase
            _log.exception("lineage emission failed for report phase %s", run_id)

    return emit


def _tiles_data_generation(
    workflows: WorkflowRepository, phase_outputs: PhaseOutputRepository, workflow: Any
) -> str | None:
    """The serving-tiles directory key = current data-preparation phase run id.

    The map client is told to fetch ``tiles/<current data-prep phase_run_id>/``
    (``api.map_generation`` reads the phase-output pointer), so the
    indicator-phase tile build must land in exactly that directory. The own
    workflow's succeeded data-preparation phase wins (race-free for
    through_descendants — the pointer commit and this launch are concurrent);
    otherwise the published pointer covers indicator-only workflows. ``None``
    (no data preparation ever succeeded) disables the build — there is no map
    to serve tiles for."""
    for phase in workflows.list_phases(workflow.id):
        if phase.phase_key == "data_preparation" and phase.status == "succeeded":
            return str(phase.id)
    state = phase_outputs.get_current(str(workflow.project_id), "", "data_preparation")
    if state is None:
        return None
    output = phase_outputs.get_output(state.current_output_id)
    return str(output.phase_run_id) if output is not None else None


def _legacy_upload_aliases(
    isolation: Any, workflow: Any, project_id: ProjectId
) -> dict[str, str]:
    """This project+owner's pre-cutover upload paths → where they now live.

    Empty for every project created after the cutover, and empty whenever the
    workflow's attribution is not a real owner id (``disabled``-mode rows carry
    the literal ``"api"``/``"workflow"``). Never raises: a catalog read that
    fails must not take a workflow down, and an empty map simply means the
    sandbox refuses the old path — which is the pre-catalog behaviour.
    """

    owner_id = owner_id_or_none(getattr(workflow, "created_by", None))
    if owner_id is None:
        return {}
    try:
        mappings = isolation.legacy_mappings_for_project(str(project_id), owner_id)
    except Exception:  # noqa: BLE001 - the catalog is a resolver aid, not a gate
        _log.exception("could not read the legacy upload catalog for %s", project_id)
        return {}
    return {m.canonical_path: m.resolved_path for m in mappings}


def _config_for(
    plane: SqliteControlPlane, workflow: Any, project_id: ProjectId
) -> ProjectConfig:
    """The configuration this phase runs against.

    The workflow's pinned snapshot when it has one, the draft otherwise. Pinned
    wins because a phase starting an hour after its workflow must run what the
    workflow recorded, not what the draft has since become — otherwise the
    workflow's own account of what it ran is wrong.

    A pinned snapshot is also the one config the uploads cutover could not
    rewrite: snapshots are immutable audit records, so their bytes still name
    the pre-cutover flat paths. The legacy catalog (§6.1a) translates those
    here, on an EXACT owner+project hit and never a prefix — which is what
    keeps a historical snapshot readable without making "under the old uploads
    root" mean "yours".
    """

    snapshot_id = workflow.config_snapshot_id
    if snapshot_id is not None:
        snapshot = plane.project_config.get_snapshot(_uuid(snapshot_id))
        raw = json.loads(snapshot.config_json)
        if isinstance(raw, dict):
            rewritten = rewrite_legacy_upload_paths(
                raw, _legacy_upload_aliases(plane.isolation, workflow, project_id)
            )
            if rewritten:
                _log.info(
                    "resolved %d pre-cutover upload path(s) for workflow %s "
                    "through the legacy catalog",
                    rewritten,
                    workflow.id,
                )
                return ProjectConfig.model_validate(normalize_draft(raw))
        return project_config_from_stored_json(snapshot.config_json)
    draft = plane.project_config.get_draft(project_id)
    if draft is None:
        # Unknown project or no draft yet — same guard as WorkflowService.create.
        # Without it, model_validate(None) surfaces as a pydantic ValidationError
        # that reads like a corrupt config rather than a missing one.
        raise UnknownProjectError(str(project_id))
    return ProjectConfig.model_validate(draft)


def _snapshot_id(workflow: Any) -> Any:
    from uuid import uuid4

    return (
        _uuid(workflow.config_snapshot_id) if workflow.config_snapshot_id else uuid4()
    )


def _uuid(value: Any) -> Any:
    from uuid import UUID

    return value if isinstance(value, UUID) else UUID(str(value))


def _lineage_emitter(context: LaunchContext) -> LineageEmitter | None:
    """The process's run-lineage emitter, or ``None`` on an app without one.

    Without this a phase emitted nothing. Only the subprocess worker built an
    emitter, so a phase's lineage depended on which executor it happened to run
    on — and indicator computation, which always runs in process by design so
    the project database stays readable, produced none at all. That is not
    something a consumer of the events can be expected to reason about.

    The one the composition root already built, not a new one: a second
    ``FileLineageEmitter`` would be a second appender on the same stream. The
    worker builds its own only because it cannot reach this object.
    """
    return context.lineage_emitter


def data_preparation_thunks(
    *,
    plane: SqliteControlPlane,
    on_phase_terminal: Any,
    link_keys: GtfsLinkKeys | None = None,
) -> Any:
    """Build the data-preparation phase's ``(build_job, build_orch)`` factory.

    The plane's legacy-upload catalog (§6.1a) translates a pre-cutover path in
    a pinned snapshot to where the cutover copied it.

    ``link_keys`` holds the keys of the project's pasted timetable links. The
    run freezes, hands to the worker and resolves its configuration without
    them (a snapshot pinned before they were kept apart has its links' keys
    taken out here too); the fetches get them on their own. ``None`` (partial
    test apps) still takes a pinned link's key out, and keeps none.

    Subprocess by default: the apply's native stack (DuckDB-spatial, GDAL, GEOS,
    PROJ, PyOsmium, OSMnx, rasterio, Arrow) is crash-prone, and isolation means a crash
    fails this phase rather than the API.

    Validation, staging and identity come from
    ``prepare_data_preparation_inputs`` — the same code the legacy route uses.
    What is *not* reused is the run-opening half: the phase run already exists,
    created by the workflow that planned it, and opening a second execution
    record is exactly what the split exists to prevent.
    """

    workflows = plane.workflow

    def factory(
        *,
        context: LaunchContext,
        backend: Any,
        paths: Any,
        workflow: Any,
        phase: PhaseRunRow,
    ) -> tuple[Any, Any]:
        from ghsci.launch.data_preparation import (
            prepare_data_preparation_inputs,
        )
        from ghsci.loaders.builtins.kept_layers import kept_folder
        from ghsci.orchestration.resolver import resolve_apply_args
        from ghsci.orchestration.worker_ipc import WorkerJob

        project_id = ProjectId(_uuid(workflow.project_id))
        # The loader plan is a pure function of the pinned snapshot, so a
        # relaunch replans identically and needs no stored-row reconstruction —
        # but required work that already failed terminally must not re-run.
        _assert_resumable(workflows.list_tasks(phase.id))
        config, link_queries = (link_keys or GtfsLinkKeys(None, None)).for_run(
            project_id, _config_for(plane, workflow, project_id)
        )
        prepared = prepare_data_preparation_inputs(
            config=config,
            paths=paths,
            repo=plane.project_config,
            project_pid=project_id,
        )
        static = prepared.static_apply
        # Idempotent on the config hash, so re-planning the same configuration
        # reuses the snapshot rather than consuming a version each time.
        snapshot = plane.project_config.create_snapshot(
            project_id, config, source="api", code_version=code_version()
        )
        # Never narrowed after the request found a newer source: under
        # ``use_available`` the loaders would be handed the project's old pins.
        source_update_mode: SourceUpdateMode = workflow.source_update_mode

        def build_job() -> Any:
            if context.deployment is None:
                raise NoSchedulableWorkError(
                    "the subprocess path needs a bound deployment to serialize"
                )
            completed = _completed_tasks(workflows, workflow, phase)
            return WorkerJob(
                # The phase run IS the execution record the worker reports
                # against; its events replay onto that phase.
                run_id=_uuid(phase.id),
                workflow_run_id=workflow.id,
                phase_run_id=phase.id,
                project_id=project_id,
                config_snapshot_id=snapshot.id,
                config_json=config.model_dump_json(),
                deployment_json=context.deployment.model_dump_json(
                    # The worker must receive real secrets (a masked
                    # DSN crashes libpq); see settings.TransportableSecret.
                    context={"reveal_secrets": True}
                ),
                canonical_pop_params=static.canonical_pop_params,
                canonical_osm_params=static.canonical_osm_params,
                canonical_region_params=static.canonical_region_params,
                canonical_gtfs_params=static.canonical_gtfs_params,
                canonical_custom_areas_params=static.canonical_custom_areas_params,
                gtfs_link_queries=link_queries,
                uploads_dir=(
                    str(paths.uploads_dir) if paths.uploads_dir is not None else None
                ),
                uploads_max_size_bytes=paths.uploads_max_size_bytes,
                staging_dir=(
                    str(paths.staging_dir) if paths.staging_dir is not None else None
                ),
                scratch_dir=str(paths.scratch_root),
                data_dir=str(paths.data_root) if paths.data_root else None,
                artifact_dir=str(paths.artifact_root),
                cache_dir=str(paths.cache_root),
                cache_catalog_path=(
                    str(paths.cache_catalog_path)
                    if paths.cache_catalog_path is not None
                    else None
                ),
                staged_paths=list(prepared.staged_paths),
                completed_task_keys=sorted(t.node_ref for t in completed),
                completed_tasks=completed,
                source_update_mode=source_update_mode,
                code_version=code_version(),
                created_by="workflow",
                trace_context=workflow.trace_context,
            )

        def build_orch() -> Any:
            project_backend = backend.open_project_backend(project_id)
            project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
            args = resolve_apply_args(
                config,
                project_backend,
                static_config=static,
                population_cache_dir=paths.population_cache_dir,
                gtfs_cache_dir=paths.gtfs_cache_dir,
                cache_root=paths.cache_root,
                cache_catalog_path=paths.cache_catalog_path,
                cache_enabled=(
                    context.deployment.cache.enabled
                    if context.deployment is not None
                    else True
                ),
                transitland_api_key=paths.transitland_api_key,
                gtfs_link_queries=link_queries,
                gtfs_link_deadline_s=(
                    context.deployment.gtfs.link_download_deadline_s
                    if context.deployment is not None
                    else None
                ),
                kept_layers=kept_folder(paths.artifact_root),
            )
            progress = WorkflowProgressBackend(
                workflows=workflows,
                phase=phase,
                project_id=workflow.project_id,
                config_snapshot_id=str(snapshot.id),
                code_version=code_version(),
                incidents=plane.incident,
                on_phase_terminal=on_phase_terminal,
            )
            orch = Orchestrator(
                global_backend=progress,
                project_backend=project_backend,
                project_id=project_id,
                config_snapshot_id=snapshot.id,
                scratch_dir=paths.scratch_root,
                artifact_dir=paths.artifact_root,
                cache_dir=paths.cache_root,
                cache_catalog_path=paths.cache_catalog_path,
                cache_enabled=(
                    context.deployment.cache.enabled
                    if context.deployment is not None
                    else True
                ),
                code_version=code_version(),
                loader_classes=args.loader_classes,
                # Ingest only. Indicators are their own phase, which is the
                # whole point of the workflow owning the sequence.
                indicator_slugs=[],
                sources=args.sources,
                params_by_role=args.params_by_role,
                network_mode=args.network_mode,
                created_by="workflow",
                trace_context=workflow.trace_context,
                event_bus=context.event_bus,
                lineage_emitter=_lineage_emitter(context),
                # The orchestrator owns the staged file from here and unlinks it
                # on terminal status.
                cleanup_paths_on_terminal=[Path(p) for p in prepared.staged_paths],
                completed_task_keys=_completed_keys(workflows, phase),
                force_refresh=source_update_mode == "force_redownload",
                source_update_mode=source_update_mode,
            )
            orch.prepare(run_row=progress.run.get(RunId(_uuid(phase.id))))
            return orch

        return build_job, build_orch

    return factory


def _completed_tasks(
    workflows: WorkflowRepository, workflow: Any, phase: PhaseRunRow
) -> list[TaskRow]:
    progress = WorkflowProgressBackend(
        workflows=workflows,
        phase=phase,
        project_id=workflow.project_id,
        config_snapshot_id=workflow.config_snapshot_id,
        code_version=workflow.code_version,
    )
    return [
        row
        for row in progress.task.list_for_run(RunId(_uuid(phase.id)))
        if row.status == "succeeded"
    ]


def _completed_keys(workflows: WorkflowRepository, phase: PhaseRunRow) -> set[str]:
    return {
        task.task_key
        for task in workflows.list_tasks(phase.id)
        if task.status == "succeeded"
    }


def _failed_indicators(stored: list[TaskRunRow]) -> dict[str, str]:
    """The indicators that failed before the phase was interrupted, with the reason."""
    return {
        task.node_ref: task.error or "failed before the run was interrupted"
        for task in stored
        if task.task_kind == "indicator_compute" and task.status == "failed"
    }


def _assert_resumable(stored: list[Any]) -> None:
    """Fail a relaunch fast when required work is already terminally failed.

    Without this, every boot re-executes the exhausted task (its retry policy
    already spent its attempts) and the phase loops instead of settling.
    """

    failed = sorted(
        task.task_key
        for task in stored
        if task.required and task.status in ("failed", "cancelled")
    )
    if failed:
        raise PhaseAlreadyFailedError(
            "required tasks permanently failed: "
            + ", ".join(failed)
            + "; start a new workflow to re-run this phase"
        )


def _stored_indicator_args(config: ProjectConfig, stored: list[Any]) -> Any:
    """Rebuild ``IndicatorRunArgs`` from the phase's durable task rows.

    Only the *slug set* comes from the rows — parameters, disabled set and
    network mode are pure functions of the pinned config. Ordering follows the
    catalog's topological order, and the deterministic uuid5 task identity
    then reproduces the exact stored DAG, so ``create_tasks`` sees a byte-equal
    replay.
    """

    from ghsci.indicators.config import disabled_slugs, indicator_params_by_slug
    from ghsci.indicators.planner import IndicatorRunArgs, catalog_execution_order

    stored_slugs = {
        task.node_ref for task in stored if task.task_kind == "indicator_compute"
    }
    ordered = [slug for slug in catalog_execution_order() if slug in stored_slugs]
    unknown = stored_slugs.difference(ordered)
    if unknown:
        raise StoredPlanDriftError(
            "durable task rows reference indicators this build does not have: "
            + ", ".join(sorted(unknown))
            + "; bump the phase implementation version"
        )
    return IndicatorRunArgs(
        indicator_slugs=ordered,
        network_mode=config.street_network.profile,
        params_by_slug=indicator_params_by_slug(config, ordered),
        disabled_slugs=sorted(disabled_slugs(config)),
    )


__all__ = [
    "NoSchedulableWorkError",
    "PhaseAlreadyFailedError",
    "StoredPlanDriftError",
    "data_preparation_thunks",
    "indicator_thunks",
]
