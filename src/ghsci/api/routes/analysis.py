"""Unified analysis state and run endpoints."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, ConfigDict

from ghsci._hashing import tagged_digest
from ghsci.api.analysis_state import AnalysisState, AnalysisStateService
from ghsci.api.apply_service import ExistingApply, cleanup_staged, prepare_apply
from ghsci.api.body import parse_project_config
from ghsci.api.dependencies import ProjectConfigRepoDep
from ghsci.api.errors import (
    InFlightConfigConflictError,
    IngestRequiredError,
    NoSchedulableIndicatorsError,
)
from ghsci.api.project_db import open_project_backend_or_404
from ghsci.api.run_launcher import (
    TERMINAL_STATUSES,
    dispatch_and_wait,
    parse_wait_seconds,
    resolve_paths,
    should_use_worker,
)
from ghsci.code_version import code_version
from ghsci.indicators import indicator_registry
from ghsci.orchestration import Orchestrator, resolve_apply_args
from ghsci.orchestration.resolver import (
    resolve_analysis_indicator_run_args,
    resolve_indicator_run_args,
)
from ghsci.orchestration.worker_ipc import WorkerJob
from ghsci.orchestration.worker_runner import spawn_worker
from ghsci.settings import ProjectConfig
from ghsci.storage.ids import ProjectId

router = APIRouter(prefix="/api/v1/projects", tags=["analysis"])

_log = logging.getLogger(__name__)


class AnalysisRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    snapshot_id: UUID | None = None
    run_id: UUID | None = None
    status: str
    indicator_count: int = 0
    state: AnalysisState


@router.get(
    "/{project_id}/analysis/state",
    status_code=status.HTTP_200_OK,
    response_model=AnalysisState,
)
def get_analysis_state(project_id: UUID, request: Request) -> AnalysisState:
    return AnalysisStateService(request.app.state.backend).get_state(
        ProjectId(project_id)
    )


@router.post(
    "/{project_id}/analysis/run",
    status_code=status.HTTP_202_ACCEPTED,
    responses={202: {"model": AnalysisRunResponse}},
)
async def run_analysis(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
) -> Response:
    backend = request.app.state.backend
    pid = ProjectId(project_id)
    repo.get_project(pid)

    state_service = AnalysisStateService(backend)
    state = state_service.get_state(pid)
    if state.overall_status == "current":
        return _analysis_response(
            project_id=project_id,
            status_text="current",
            state=state,
        )

    config = await parse_project_config(request)
    fingerprints = state_service.compute_fingerprints(config)
    run_loaders = state.map_layers.status != "current"
    if run_loaders:
        response = await _run_combined_analysis(
            project_id=project_id,
            pid=pid,
            repo=repo,
            request=request,
            config=config,
            fingerprints=fingerprints.model_dump(mode="json"),
        )
    else:
        response = await _run_indicator_phase(
            project_id=project_id,
            pid=pid,
            repo=repo,
            request=request,
            config=config,
            fingerprints=fingerprints.model_dump(mode="json"),
        )
    return response


async def _run_combined_analysis(
    *,
    project_id: UUID,
    pid: ProjectId,
    repo: Any,
    request: Request,
    config: ProjectConfig,
    fingerprints: dict[str, str],
) -> Response:
    backend = request.app.state.backend
    deployment = getattr(request.app.state, "deployment", None)
    paths = resolve_paths(request, pid)
    outcome = prepare_apply(
        config=config,
        paths=paths,
        backend=backend,
        repo=repo,
        project_pid=pid,
        force_refresh=False,
        trace_context=request.headers.get("traceparent"),
        run_kind="analysis",
        identity_tag="analysis",
        extra_intent={
            "analysis_fingerprints": fingerprints,
            "phases": ["map_layers", "indicators"],
        },
    )
    if isinstance(outcome, ExistingApply):
        return _analysis_response(
            project_id=project_id,
            snapshot_id=outcome.existing_snap.id,
            run_id=outcome.existing_run.id,
            status_text=outcome.existing_run.status,
            state=AnalysisStateService(backend).get_state(pid),
            headers={"Location": f"/api/v1/runs/{outcome.existing_run.id}"},
        )

    run_row = outcome.run_row
    snapshot = outcome.snapshot
    static_apply = outcome.static_apply
    staged_paths = outcome.staged_paths

    def _fail_run_and_cleanup(label: str, exc: Exception) -> None:
        try:
            backend.run.complete_run(
                run_row.id,
                status="failed",
                completed_at=datetime.now(UTC),
                error=f"{label}: {type(exc).__name__}: {exc}",
            )
        except Exception:
            _log.warning(
                "could not mark analysis run %s failed", run_row.id, exc_info=True
            )
        cleanup_staged(staged_paths)

    use_worker = should_use_worker(deployment, run_kind="analysis")
    orch: Any = None
    handle: Any = None
    if use_worker:
        assert deployment is not None
        backend.close_project_backend(pid)
        job = WorkerJob(
            run_id=run_row.id,
            project_id=pid,
            config_snapshot_id=snapshot.id,
            run_kind="analysis",
            config_json=config.model_dump_json(),
            deployment_json=deployment.model_dump_json(),
            canonical_pop_params=static_apply.canonical_pop_params,
            canonical_osm_params=static_apply.canonical_osm_params,
            canonical_region_params=static_apply.canonical_region_params,
            canonical_gtfs_params=static_apply.canonical_gtfs_params,
            uploads_dir=str(paths.uploads_dir)
            if paths.uploads_dir is not None
            else None,
            uploads_max_size_bytes=paths.uploads_max_size_bytes,
            staging_dir=str(paths.staging_dir)
            if paths.staging_dir is not None
            else None,
            scratch_dir=str(paths.scratch_root),
            artifact_dir=str(paths.artifact_root),
            cache_dir=str(paths.cache_root),
            staged_paths=list(staged_paths),
            code_version=code_version(),
            created_by="api",
            trace_context=request.headers.get("traceparent"),
            force_refresh=False,
        )
        workers = request.app.state.workers

        def _drop_worker(_handle: Any, _rid: Any = run_row.id) -> None:
            workers.pop(_rid, None)

        try:
            handle = spawn_worker(
                job,
                backend=backend,
                bus=request.app.state.event_bus,
                on_done=_drop_worker,
            )
        except Exception as exc:
            _fail_run_and_cleanup("worker_spawn", exc)
            raise
        workers[run_row.id] = handle
    else:
        try:
            project_backend = backend.open_project_backend(pid)
            project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
            args = resolve_apply_args(
                config,
                project_backend,
                static_config=static_apply,
                population_cache_dir=paths.population_cache_dir,
                gtfs_cache_dir=paths.gtfs_cache_dir,
            )
            ind_args = resolve_analysis_indicator_run_args(
                config,
                project_backend,
                loader_classes=args.loader_classes,
                params_by_role=args.params_by_role,
            )
            if not ind_args.indicator_slugs:
                raise NoSchedulableIndicatorsError(str(pid))
            orch = Orchestrator(
                global_backend=backend,
                project_backend=project_backend,
                project_id=pid,
                config_snapshot_id=snapshot.id,
                scratch_dir=paths.scratch_root,
                artifact_dir=paths.artifact_root,
                cache_dir=paths.cache_root,
                code_version=code_version(),
                loader_classes=args.loader_classes,
                indicator_slugs=ind_args.indicator_slugs,
                sources=args.sources,
                params_by_role=args.params_by_role,
                params_by_slug=ind_args.params_by_slug,
                network_mode=args.network_mode,
                created_by="api",
                trace_context=request.headers.get("traceparent"),
                event_bus=request.app.state.event_bus,
                lineage_emitter=request.app.state.lineage_emitter,
                cleanup_paths_on_terminal=[Path(path_str) for path_str in staged_paths],
            )
            run_row = orch.prepare(run_row=run_row)
        except Exception as exc:
            _fail_run_and_cleanup("analysis_setup", exc)
            raise

    final_status = await dispatch_and_wait(
        run_row=run_row,
        use_worker=use_worker,
        handle=handle,
        orch=orch,
        backend=backend,
        wait_s=parse_wait_seconds(request.headers.get("prefer")),
    )
    headers = {"Location": f"/api/v1/runs/{run_row.id}"}
    if final_status in TERMINAL_STATUSES:
        state = AnalysisStateService(backend).get_state(pid)
    else:
        state = AnalysisStateService(backend).get_state(pid)
    return _analysis_response(
        project_id=project_id,
        snapshot_id=snapshot.id,
        run_id=run_row.id,
        status_text=final_status,
        state=state,
        headers=headers,
    )


async def _run_indicator_phase(
    *,
    project_id: UUID,
    pid: ProjectId,
    repo: Any,
    request: Request,
    config: ProjectConfig,
    fingerprints: dict[str, str],
) -> Response:
    backend = request.app.state.backend
    ingest = AnalysisStateService(backend).latest_current_ingestion(
        pid, fingerprints["map_layers"]
    )
    if ingest is None:
        raise IngestRequiredError(str(pid))
    snapshot = repo.get_snapshot(ingest.config_snapshot_id)
    identity = tagged_digest("analysis-indicators", fingerprints["indicators"])

    existing = backend.run.find_in_flight(pid, scenario_id=None)
    if existing is not None:
        if existing.intent_json.get("identity_hash") == identity:
            return _analysis_response(
                project_id=project_id,
                snapshot_id=snapshot.id,
                run_id=existing.id,
                status_text=existing.status,
                state=AnalysisStateService(backend).get_state(pid),
                headers={"Location": f"/api/v1/runs/{existing.id}"},
            )
        raise InFlightConfigConflictError(
            in_flight_run_id=str(existing.id),
            in_flight_config_hash=existing.intent_json.get("identity_hash"),
            request_config_hash=identity,
        )

    project_backend = open_project_backend_or_404(request, project_id)
    project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
    ind_args = resolve_indicator_run_args(config, project_backend)
    if not ind_args.indicator_slugs:
        raise NoSchedulableIndicatorsError(str(pid))
    run_row, was_opened = backend.run.open_run_if_none_in_flight(
        project_id=pid,
        config_snapshot_id=snapshot.id,
        kind="analysis",
        intent_json={
            "source": "api",
            "identity_hash": identity,
            "analysis_fingerprints": fingerprints,
            "phases": ["indicators"],
            "indicator_slugs": list(ind_args.indicator_slugs),
        },
        scenario_id=None,
        created_by="api",
        code_version=code_version(),
        trace_context=request.headers.get("traceparent"),
    )
    if not was_opened:
        return _analysis_response(
            project_id=project_id,
            snapshot_id=snapshot.id,
            run_id=run_row.id,
            status_text=run_row.status,
            state=AnalysisStateService(backend).get_state(pid),
            headers={"Location": f"/api/v1/runs/{run_row.id}"},
        )
    try:
        orch = Orchestrator(
            global_backend=backend,
            project_backend=project_backend,
            project_id=pid,
            config_snapshot_id=snapshot.id,
            scratch_dir=resolve_paths(request, pid).scratch_root,
            artifact_dir=resolve_paths(request, pid).artifact_root,
            code_version=code_version(),
            loader_classes=[],
            indicator_slugs=ind_args.indicator_slugs,
            sources={},
            params_by_role={},
            params_by_slug=ind_args.params_by_slug,
            network_mode=ind_args.network_mode,
            created_by="api",
            trace_context=request.headers.get("traceparent"),
            event_bus=request.app.state.event_bus,
            lineage_emitter=request.app.state.lineage_emitter,
        )
        run_row = orch.prepare(run_row=run_row)
    except Exception as exc:
        backend.run.complete_run(
            run_row.id,
            status="failed",
            completed_at=datetime.now(UTC),
            error=f"analysis_indicator_setup: {type(exc).__name__}: {exc}",
        )
        raise
    final_status = await dispatch_and_wait(
        run_row=run_row,
        use_worker=False,
        handle=None,
        orch=orch,
        backend=backend,
        wait_s=parse_wait_seconds(request.headers.get("prefer")),
    )
    return _analysis_response(
        project_id=project_id,
        snapshot_id=snapshot.id,
        run_id=run_row.id,
        status_text=final_status,
        indicator_count=len(ind_args.indicator_slugs),
        state=AnalysisStateService(backend).get_state(pid),
        headers={"Location": f"/api/v1/runs/{run_row.id}"},
    )


def _analysis_response(
    *,
    project_id: UUID,
    status_text: str,
    state: AnalysisState,
    snapshot_id: UUID | None = None,
    run_id: UUID | None = None,
    indicator_count: int = 0,
    headers: dict[str, str] | None = None,
) -> Response:
    payload = AnalysisRunResponse(
        project_id=project_id,
        snapshot_id=snapshot_id,
        run_id=run_id,
        status=status_text,
        indicator_count=indicator_count,
        state=state,
    )
    return Response(
        content=payload.model_dump_json(),
        status_code=status.HTTP_202_ACCEPTED,
        headers=headers or {},
        media_type="application/json",
    )


__all__ = ["router"]
