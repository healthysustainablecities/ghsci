"""``/api/v1/projects`` endpoints.

- ``PUT  /api/v1/projects/{project_id}/draft`` — autosave the partial
  work-in-progress config (permissive; validated only at apply).
- ``POST /api/v1/projects/{project_id}/data-preparation/run`` — snapshot the config
  and launch an orchestrator run; returns ``run_id`` immediately.
- ``GET  /api/v1/projects/{project_id}/snapshots`` — cursor-paged list,
  newest-first.
- ``GET  /api/v1/projects/{project_id}/snapshots/{snapshot_id}`` —
  single snapshot detail.

Per ``12_ORCHESTRATION.md`` "API surface": apply is project-level
idempotent — a second POST while one is in-flight returns the
existing run rather than starting a new one.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from ghsci.api.body import parse_project_config
from ghsci.api.builtin_examples import BUILTIN_EXAMPLE_CODENAMES
from ghsci.api.data_preparation_service import (
    ExistingDataPreparation,
    cleanup_staged,
    prepare_data_preparation,
)
from ghsci.api.dependencies import DbGateDep, ProjectConfigRepoDep
from ghsci.api.errors import DraftNotFoundError, ProtectedProjectError
from ghsci.api.idempotency import (
    CachedResponse,
    IdempotencyStore,
    get_store,
    validate_key,
)
from ghsci.api.maintenance_service import (
    CuratedIntegrityAudit,
    audit_curated_integrity,
    repair_curated_integrity,
)
from ghsci.api.pagination import (
    PageEnvelope,
    decode_cursor,
    encode_cursor,
)
from ghsci.api.run_launcher import (
    LaunchContext,
    dispatch_and_wait,
    launch_run,
    parse_wait_seconds,
    resolve_paths,
    should_use_worker,
)
from ghsci.catalog.resolution import hash_project_config
from ghsci.code_version import code_version
from ghsci.indicators import indicator_registry
from ghsci.orchestration import (
    Orchestrator,
    resolve_apply_args,
)
from ghsci.orchestration.worker_ipc import WorkerJob
from ghsci.settings.serialization import project_config_json_to_yaml
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.project_config import (
    ConfigSnapshot,
    ProjectInUseError,
    ProjectRecord,
    UnknownSnapshotError,
)
from ghsci.storage.interfaces.run import TERMINAL_RUN_STATUSES

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])

RunStatus = Literal[
    "pending",
    "running",
    "succeeded",
    "partial_success",
    "failed",
    "cancelled",
]


class ProjectSummary(BaseModel):
    """A project's identity row: both the ``GET /api/v1/projects`` list item
    (web selector) and the ``save_draft`` response — the same four identity
    fields."""

    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    codename: str
    name: str
    created_at: datetime

    @classmethod
    def from_record(cls, record: ProjectRecord) -> ProjectSummary:
        return cls(
            project_id=record.id,
            codename=record.codename,
            name=record.name,
            created_at=record.created_at,
        )


class DraftBody(BaseModel):
    """Permissive validation for ``PUT …/draft``. The draft is a
    work-in-progress, possibly-incomplete config (see
    ``04_CONFIGURATION_MANAGEMENT.md`` "Draft vs snapshot"), so the
    only hard requirement is the identity needed for the ``projects``
    row; every other section is optional and passes through via
    ``extra="allow"``. Full ``ProjectConfig`` validation is deferred
    to apply."""

    model_config = ConfigDict(extra="allow")

    name: str = Field(min_length=1)
    codename: str = Field(min_length=1)


class DataPreparationRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    snapshot_id: UUID
    config_hash: str
    config_version: int
    code_version: str
    run_id: UUID
    status: RunStatus
    idempotent_replayed: bool = False


@router.get("", status_code=status.HTTP_200_OK)
async def list_projects(
    repo: ProjectConfigRepoDep, gate: DbGateDep
) -> list[ProjectSummary]:
    """All projects, newest-first — powers the web project selector."""
    return await gate.run(
        lambda: [ProjectSummary.from_record(r) for r in repo.list_projects()],
        label="projects:list",
    )


@router.put("/{project_id}/draft", status_code=status.HTTP_200_OK)
async def save_draft(
    project_id: UUID,
    draft: DraftBody,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
) -> ProjectSummary:
    """Persist the project's work-in-progress draft config.

    Unlike apply (a complete, validated ``ProjectConfig``), this accepts
    a **partial** config object and stores it verbatim. Only ``name`` /
    ``codename`` are required (for the ``projects`` identity row); every
    other section is optional. Completeness is validated only at apply."""

    def _save() -> ProjectSummary:
        record = repo.save_draft(
            ProjectId(project_id),
            name=draft.name,
            codename=draft.codename,
            config=draft.model_dump(),
        )
        return ProjectSummary.from_record(record)

    return await gate.run(_save, label="projects:save-draft")


@router.get("/{project_id}/draft", status_code=status.HTTP_200_OK)
async def get_draft(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
) -> dict[str, Any]:
    """The project's current draft config. 404s distinguish an unknown
    project (``not_found``) from a project that has no draft yet
    (``no_draft``); the web store hydrates from defaults on either.

    YAML rendering is served by the stateless ``POST /api/v1/config/annotate``
    (which renders the *current* client config, not the persisted draft)."""

    def _get() -> dict[str, Any]:
        repo.get_project(ProjectId(project_id))  # → 404 not_found if absent
        draft = repo.get_draft(ProjectId(project_id))
        if draft is None:
            raise DraftNotFoundError(str(project_id))
        return draft

    return await gate.run(_get, label="projects:get-draft")


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: UUID, request: Request, repo: ProjectConfigRepoDep
) -> Response:
    """Delete a project and ALL its state — global rows (snapshots/runs/tasks),
    the per-project spatial DB, and on-disk artifacts. **Irreversible.**

    ``204`` on success, ``404`` if the project is unknown, ``409`` if a run is
    in flight, ``403`` if it is a built-in example fixture (those are seeded +
    reconciled by the server and can't be removed). The backend orchestrates the
    cross-tier + filesystem cleanup.

    The fixture guard lives HERE, not in ``backend.delete_project`` — factory
    reset (``delete_all_projects``) and the startup reconcile's dedupe both call
    the backend method directly and MUST still be able to remove the example."""

    def _delete() -> None:
        record = repo.get_project(ProjectId(project_id))  # -> 404 if unknown
        if record.codename in BUILTIN_EXAMPLE_CODENAMES:
            raise ProtectedProjectError(record.codename)
        request.app.state.backend.delete_project(ProjectId(project_id))

    await request.app.state.db_gate.run(_delete, label="projects:delete")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{project_id}/reset", status_code=status.HTTP_204_NO_CONTENT)
async def reset_project(project_id: UUID, request: Request) -> Response:
    """Reset a project's DATA but KEEP its config — wipes features/observations/
    indicator results + derived artifacts and the project's runs/tasks, leaving
    the project identity, draft, and config snapshots so a re-apply rebuilds it
    from scratch. The data-only counterpart to ``DELETE /{id}``.

    ``204`` on success, ``404`` if the project is unknown, ``409`` if a run is
    in flight. The backend orchestrates the cross-tier + filesystem wipe."""
    await request.app.state.db_gate.run(
        lambda: request.app.state.backend.reset_project(ProjectId(project_id)),
        label="projects:reset",
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{project_id}/curated-integrity",
    status_code=status.HTTP_200_OK,
    response_model=CuratedIntegrityAudit,
)
async def audit_project_curated_integrity(
    project_id: UUID, request: Request, gate: DbGateDep
) -> CuratedIntegrityAudit:
    """Audit current curated dependent rows for one project.

    This is the production diagnostic for stale canonical attachments: current
    observations on retired features, current relationships with retired
    endpoints, and choropleth layers whose current features lack current values.
    """
    backend = request.app.state.backend
    pid = ProjectId(project_id)

    def _audit() -> CuratedIntegrityAudit:
        backend.project_config.get_project(pid)
        in_flight = backend.run.find_in_flight(pid, scenario_id=None)
        if in_flight is not None:
            raise ProjectInUseError(str(pid))
        project_backend = backend.open_project_backend(pid)
        return audit_curated_integrity(project_backend)

    return await gate.run(_audit, label="curated-integrity:audit")


@router.post(
    "/{project_id}/curated-integrity/repair",
    status_code=status.HTTP_200_OK,
    response_model=CuratedIntegrityAudit,
)
async def repair_project_curated_integrity(
    project_id: UUID, request: Request, gate: DbGateDep
) -> CuratedIntegrityAudit:
    """Retire invalid current dependent rows and invalidate layer cache.

    The repair is intentionally conservative: it does not guess-remap values.
    Affected projects should be re-applied afterwards so loaders re-emit
    authoritative observations against current feature row IDs.
    """
    backend = request.app.state.backend
    pid = ProjectId(project_id)

    def _repair() -> CuratedIntegrityAudit:
        backend.project_config.get_project(pid)
        in_flight = backend.run.find_in_flight(pid, scenario_id=None)
        if in_flight is not None:
            raise ProjectInUseError(str(pid))
        project_backend = backend.open_project_backend(pid)
        audit = repair_curated_integrity(project_backend)
        backend.project_layers_manifest.delete(pid)
        return audit

    return await gate.run(_repair, label="curated-integrity:repair")


def _build_data_preparation_payload(
    snapshot: ConfigSnapshot, run_id: UUID, run_status: str
) -> dict[str, object]:
    # ``run_status`` comes from the runs table, whose CHECK constraint
    # matches the ``RunStatus`` literal; Pydantic re-validates at runtime.
    return DataPreparationRunResponse(
        project_id=snapshot.project_id,
        snapshot_id=snapshot.id,
        config_hash=snapshot.config_hash,
        config_version=snapshot.config_version,
        code_version=snapshot.code_version,
        run_id=run_id,
        status=cast("RunStatus", run_status),
    ).model_dump(mode="json")


@router.post(
    "/{project_id}/data-preparation/run",
    status_code=status.HTTP_202_ACCEPTED,
    responses={202: {"model": DataPreparationRunResponse}},
)
async def run_data_preparation(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
    refresh: Annotated[bool, Query()] = False,
) -> Response:
    # ``refresh=true`` is the per-apply 'refresh sources' bust: re-download /
    # re-compute every cached artifact and open fresh ingestion runs (pull the
    # latest upstream snapshot). Operational only — NOT part of the config
    # snapshot or the apply identity, so a refresh of an unchanged config is a
    # normal new run (not an idempotent replay of the cached build).
    force_refresh = refresh
    config = await parse_project_config(request)
    # ---- Idempotency-Key short-circuit (per 17_API_DESIGN.md) ----
    idempotency_key = request.headers.get("idempotency-key")
    cache_key: str | None = None
    if idempotency_key is not None:
        validate_key(idempotency_key)
        # The Idempotency-Key body fingerprint IS the ProjectConfig hash. Route
        # it through hash_project_config — the single sanctioned ProjectConfig
        # hashing entry (deliberately model_dump_json, NOT canonical_digest, so
        # it matches the snapshot's stored config_json byte-for-byte) — rather
        # than re-inlining the model_dump_json + sha256 here.
        _, body_hash = hash_project_config(config)
        cache_key = IdempotencyStore.cache_key(
            request.method, request.url.path, idempotency_key
        )
        store = get_store(request)
        cached = store.begin(cache_key, body_hash)
        if cached is not None:
            replay_headers = dict(cached.headers)
            replay_headers["Idempotent-Replayed"] = "true"
            return Response(
                content=cached.body,
                status_code=cached.status,
                headers=replay_headers,
                media_type=replay_headers.get("content-type", "application/json"),
            )

    backend = request.app.state.backend
    gate = request.app.state.db_gate
    project_pid = ProjectId(project_id)
    # Bound up-front so the post-try dispatch block (and the cleanup
    # closures) can never hit an UnboundLocalError; exactly one of
    # ``orch``/``handle`` is populated in Phase 5 depending on ``use_worker``,
    # and ``run_row`` is assigned by the Phase-3+4 open.
    use_worker = False
    orch: Any = None
    handle: Any = None
    run_row: Any = None

    try:
        deployment = getattr(request.app.state, "deployment", None)
        paths = resolve_paths(request, project_pid)

        def _existing_run_response(
            existing_run: Any, existing_snap: ConfigSnapshot
        ) -> Response:
            """The 202 for "an apply with this identity is already in flight".
            Caches itself under the Idempotency-Key (route-scoped store)."""
            payload = _build_data_preparation_payload(
                existing_snap, existing_run.id, existing_run.status
            )
            body = json.dumps(payload).encode("utf-8")
            headers = {
                "content-type": "application/json",
                "Location": f"/api/v1/runs/{existing_run.id}",
            }
            if cache_key is not None:
                get_store(request).store(
                    cache_key,
                    CachedResponse(
                        body=body, status=status.HTTP_202_ACCEPTED, headers=headers
                    ),
                )
            return Response(
                content=body,
                status_code=status.HTTP_202_ACCEPTED,
                headers=headers,
                media_type="application/json",
            )

        # Phases 1-4 (validate+stage -> identity -> immutability -> in-flight ->
        # atomic open) live in data_preparation_service.prepare_data_preparation.
        # It owns staged-copy
        # cleanup on every non-owner exit; the route keeps idempotency (the store
        # is request-scoped: a different-identity conflict or any error is
        # discarded by the ``except`` below) and dispatch.
        outcome = await gate.run(
            lambda: prepare_data_preparation(
                config=config,
                paths=paths,
                backend=backend,
                repo=repo,
                project_pid=project_pid,
                force_refresh=force_refresh,
                trace_context=request.state.traceparent,
            ),
            label="data-preparation:prepare",
        )
        if isinstance(outcome, ExistingDataPreparation):
            return _existing_run_response(outcome.existing_run, outcome.existing_snap)
        # DataPreparationPlan — this request owns the freshly-opened run.
        run_row = outcome.run_row
        snapshot = outcome.snapshot
        static_apply = outcome.static_apply
        staged_paths = outcome.staged_paths
        canonical_pop_params = static_apply.canonical_pop_params
        canonical_osm_params = static_apply.canonical_osm_params
        canonical_region_params = static_apply.canonical_region_params
        canonical_gtfs_params = static_apply.canonical_gtfs_params

        # A successful refresh can change source bytes while the ProjectConfig
        # hash stays identical, so manifest_cache_version(config_hash) would not
        # move. Drop any materialized Explore manifest as soon as this apply owns
        # the project; the next /layers read will rebuild from the freshly
        # ingested project DB.
        await gate.run(
            lambda: backend.project_layers_manifest.delete(project_pid),
            label="data-preparation:manifest-delete",
        )

        use_worker = should_use_worker(deployment, run_kind="data_preparation")

        def _build_job() -> WorkerJob:
            # Worker path (production default for a real DuckDB deployment): process
            # isolation for the apply's crash-prone native stack
            # (DuckDB-spatial/GDAL/GEOS/PROJ/pyrosm/rasterio/Arrow) so a crash fails
            # only this run, not the API.
            assert deployment is not None
            return WorkerJob(
                run_id=run_row.id,
                project_id=project_pid,
                config_snapshot_id=snapshot.id,
                config_json=config.model_dump_json(),
                deployment_json=deployment.model_dump_json(),
                canonical_pop_params=canonical_pop_params,
                canonical_osm_params=canonical_osm_params,
                canonical_region_params=canonical_region_params,
                canonical_gtfs_params=canonical_gtfs_params,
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
                staged_paths=list(staged_paths),
                code_version=code_version(),
                created_by="api",
                trace_context=request.state.traceparent,
                force_refresh=force_refresh,
            )

        def _build_orch() -> tuple[Orchestrator, Any]:
            # In-process path: open the project backend, resolve the loader chain,
            # build the DAG, and mark the run running. The orchestrator owns the
            # staged file from here — it unlinks it on terminal status (Codex M6
            # review #16).
            project_backend = backend.open_project_backend(project_pid)
            project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
            args = resolve_apply_args(
                config,
                project_backend,
                static_config=static_apply,
                population_cache_dir=paths.population_cache_dir,
                gtfs_cache_dir=paths.gtfs_cache_dir,
                transitland_api_key=paths.transitland_api_key,
            )
            orch = Orchestrator(
                global_backend=backend,
                project_backend=project_backend,
                project_id=project_pid,
                config_snapshot_id=snapshot.id,
                scratch_dir=paths.scratch_root,
                artifact_dir=paths.artifact_root,
                cache_dir=paths.cache_root,
                code_version=code_version(),
                loader_classes=args.loader_classes,
                # Data preparation = ingest-only. Indicators run as a separate
                # ``indicator_computation`` run (POST …/indicators/run).
                indicator_slugs=[],
                sources=args.sources,
                params_by_role=args.params_by_role,
                network_mode=args.network_mode,
                created_by="api",
                trace_context=request.state.traceparent,
                event_bus=request.app.state.event_bus,
                lineage_emitter=request.app.state.lineage_emitter,
                cleanup_paths_on_terminal=[Path(p) for p in staged_paths],
                force_refresh=force_refresh,
                pmtiles_enabled=(
                    deployment.spatial_serving.pmtiles_enabled
                    if deployment is not None
                    else False
                ),
                tippecanoe_path=(
                    deployment.spatial_serving.tippecanoe_path
                    if deployment is not None
                    else "tippecanoe"
                ),
                pmtiles_timeout_s=(
                    deployment.spatial_serving.materialization_timeout_s
                    if deployment is not None
                    else 600
                ),
            )
            return orch, orch.prepare(run_row=run_row)

        # ---- Phase 5: launch (worker or in-process). The branch + best-effort
        # fail-marking is shared with the indicator-run route via
        # run_launcher.launch_run so the two paths can never drift. ----
        orch, handle, run_row = await gate.run(
            lambda: launch_run(
                context=LaunchContext.from_app_state(request.app.state),
                backend=backend,
                run_row=run_row,
                use_worker=use_worker,
                project_id=project_pid,
                build_job=_build_job,
                build_orch=_build_orch,
                cleanup=lambda: cleanup_staged(staged_paths),
            ),
            label="data-preparation:launch",
        )
    except Exception:
        if cache_key is not None:
            get_store(request).discard(cache_key)
        raise

    # ---- Dispatch + optional Prefer: wait ----
    # The run is always reachable via GET /runs/{id} regardless of when the HTTP
    # request returns; ``Prefer: wait=N`` only bounds how long we block for a
    # terminal status before returning the in-progress run.
    wait_s = parse_wait_seconds(request.headers.get("prefer"))
    final_status = await dispatch_and_wait(
        run_row=run_row,
        use_worker=use_worker,
        handle=handle,
        orch=orch,
        backend=backend,
        wait_s=wait_s,
        gate=gate,
    )

    payload = _build_data_preparation_payload(snapshot, run_row.id, final_status)
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "content-type": "application/json",
        "Location": f"/api/v1/runs/{run_row.id}",
    }
    # Only claim the preference was honored when the run actually reached a
    # terminal status within the window — a timed-out wait can leave the
    # status "pending" (worker path) as well as "running" (RFC 7240).
    if wait_s > 0 and final_status in TERMINAL_RUN_STATUSES:
        headers["Preference-Applied"] = f"wait={int(wait_s)}"

    response = Response(
        content=body,
        status_code=status.HTTP_202_ACCEPTED,
        headers=headers,
        media_type="application/json",
    )
    if cache_key is not None:
        get_store(request).store(
            cache_key,
            CachedResponse(body=body, status=status.HTTP_202_ACCEPTED, headers=headers),
        )
    return response


class SnapshotSummary(BaseModel):
    """Trimmed snapshot row for list endpoints — omits ``config_json``."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    project_id: UUID
    config_version: int
    config_hash: str
    source: Literal["web_form", "yaml_import", "api", "cli"]
    code_version: str
    created_by: str | None
    created_at: datetime

    @classmethod
    def from_snapshot(cls, snapshot: ConfigSnapshot) -> SnapshotSummary:
        return cls(
            id=snapshot.id,
            project_id=snapshot.project_id,
            config_version=snapshot.config_version,
            config_hash=snapshot.config_hash,
            source=snapshot.source,
            code_version=snapshot.code_version,
            created_by=snapshot.created_by,
            created_at=snapshot.created_at,
        )


@router.get("/{project_id}/snapshots", status_code=status.HTTP_200_OK)
async def list_snapshots(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
    limit: int = Query(default=50, ge=1, le=200),
    page_token: str | None = Query(default=None),
) -> PageEnvelope[SnapshotSummary]:
    snapshots = await gate.run(
        lambda: repo.list_snapshots(ProjectId(project_id)), label="projects:snapshots"
    )  # newest-first

    start = 0
    if page_token is not None:
        # Decode errors propagate as typed exceptions; the central
        # exception handlers in ``ghsci.api.errors`` translate them to
        # RFC 9457 problem+json.
        cursor = decode_cursor(page_token)
        after_id = cursor.get("after_id")
        for index, snapshot in enumerate(snapshots):
            if str(snapshot.id) == after_id:
                start = index + 1
                break
        else:
            # Cursor refers to a snapshot we no longer have — treat as
            # exhausted rather than an error so retries on a re-imported
            # project don't loop.
            return PageEnvelope[SnapshotSummary](items=[])

    page = snapshots[start : start + limit]
    next_token: str | None = None
    if len(snapshots) > start + limit:
        next_token = encode_cursor({"after_id": str(page[-1].id)})

    return PageEnvelope[SnapshotSummary](
        items=[SnapshotSummary.from_snapshot(s) for s in page],
        next_page_token=next_token,
        total_estimate=len(snapshots),
    )


@router.get(
    "/{project_id}/snapshots/{snapshot_id}",
    status_code=status.HTTP_200_OK,
)
async def get_snapshot(
    project_id: UUID,
    snapshot_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
    gate: DbGateDep,
) -> Response:
    snapshot = await gate.run(
        lambda: repo.get_snapshot(ConfigSnapshotId(snapshot_id)),
        label="snapshots:get",
    )
    if snapshot.project_id != project_id:
        # Snapshot exists but belongs to a different project; surface as
        # 404 to avoid leaking cross-project ids via timing.
        raise UnknownSnapshotError(str(snapshot_id))

    if "yaml" in request.headers.get("accept", ""):
        return Response(
            content=project_config_json_to_yaml(snapshot.config_json),
            media_type="application/yaml",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="snapshot-{snapshot.id}.yaml"'
                ),
            },
        )
    return Response(
        content=snapshot.model_dump_json(),
        media_type="application/json",
    )
