"""``/api/v1/projects`` endpoints.

- ``PUT  /api/v1/projects/{project_id}/draft`` — autosave the partial
  work-in-progress config (permissive; validated only at apply).
- ``POST /api/v1/projects/{project_id}/apply`` — snapshot the config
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

import asyncio
import hashlib
import json
import logging
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from ghsci.api.body import parse_project_config
from ghsci.api.dependencies import ProjectConfigRepoDep
from ghsci.api.errors import DraftNotFoundError, InFlightConfigConflictError
from ghsci.api.idempotency import (
    CachedResponse,
    IdempotencyStore,
    get_store,
    validate_key,
)
from ghsci.api.pagination import (
    PageEnvelope,
    decode_cursor,
    encode_cursor,
)
from ghsci.catalog.resolution import hash_project_config
from ghsci.code_version import code_version
from ghsci.indicators import indicator_registry
from ghsci.orchestration import (
    Orchestrator,
    UnresolvableConfigError,
    resolve_apply_args,
    validate_static_apply_config,
)
from ghsci.orchestration.worker_ipc import WorkerJob
from ghsci.orchestration.worker_runner import spawn_worker
from ghsci.settings.serialization import project_config_json_to_yaml
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.project_config import (
    ConfigSnapshot,
    ProjectRecord,
    UnknownProjectError,
    UnknownSnapshotError,
)

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])

_log = logging.getLogger(__name__)

RunStatus = Literal[
    "pending",
    "running",
    "succeeded",
    "partial_success",
    "failed",
    "cancelled",
]

_TERMINAL_STATUSES = frozenset({"succeeded", "partial_success", "failed", "cancelled"})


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


class ApplyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    snapshot_id: UUID
    config_hash: str
    config_version: int
    code_version: str
    run_id: UUID
    status: RunStatus
    idempotent_replayed: bool = False


@dataclass(frozen=True)
class _ApplyPaths:
    """Every deployment-derived filesystem location the apply path needs,
    resolved once per request. With no deployment bound (MemoryBackend /
    tests that wire a backend directly via ``create_app(backend)``), the
    OS tempdir stands in and uploads/staging are disabled.

    - ``scratch_root``: parent under which the orchestrator materializes a
      per-run scratch subdirectory inside ``prepare()``. No filesystem I/O
      here — the orchestrator owns the ``mkdir`` once the run_id exists.
    - ``artifact_root``: durable per-project root for loader-emitted files
      referenced from canonical rows (e.g. NetworkLoader's pickled graph);
      survives scratch TTL cleanup. Codex slice-4 review round 3 #1.
    - ``population_cache_dir``: shared across projects so the (large)
      per-country/tile population download happens once; the subprocess
      worker derives the same via ``deployment.cache.dir_for``.
    """

    uploads_dir: Path | None
    uploads_max_size_bytes: int | None
    staging_dir: Path | None
    population_cache_dir: Path
    cache_root: Path
    scratch_root: Path
    artifact_root: Path


def _resolve_paths(request: Request, project_id: ProjectId) -> _ApplyPaths:
    deployment = getattr(request.app.state, "deployment", None)
    if deployment is None:
        tmp = Path(tempfile.gettempdir())
        return _ApplyPaths(
            uploads_dir=None,
            uploads_max_size_bytes=None,
            staging_dir=None,
            population_cache_dir=Path("data") / "cache" / "population",
            cache_root=Path("data") / "cache",
            scratch_root=tmp / "ghsci-scratch",
            artifact_root=tmp / "ghsci-artifacts" / str(project_id),
        )
    data_dir = Path(deployment.storage.data_dir)
    return _ApplyPaths(
        uploads_dir=deployment.storage.uploads_dir,
        uploads_max_size_bytes=deployment.storage.uploads_max_size_bytes,
        staging_dir=data_dir / "staging",
        population_cache_dir=deployment.cache.dir_for("population"),
        # Cross-project Tier-1 cache root (``cache.dir``); each loader namespaces
        # under it (``cache.dir/osm`` etc.). ``cache.enabled=False`` disables
        # caching globally; loaders fall back to recompute when this is unused.
        cache_root=deployment.cache.dir,
        scratch_root=data_dir / "scratch",
        artifact_root=data_dir / "artifacts" / str(project_id),
    )


@router.get("", status_code=status.HTTP_200_OK)
def list_projects(repo: ProjectConfigRepoDep) -> list[ProjectSummary]:
    """All projects, newest-first — powers the web project selector."""
    return [ProjectSummary.from_record(record) for record in repo.list_projects()]


@router.put("/{project_id}/draft", status_code=status.HTTP_200_OK)
def save_draft(
    project_id: UUID,
    draft: DraftBody,
    repo: ProjectConfigRepoDep,
) -> ProjectSummary:
    """Persist the project's work-in-progress draft config.

    Unlike apply (a complete, validated ``ProjectConfig``), this accepts
    a **partial** config object and stores it verbatim. Only ``name`` /
    ``codename`` are required (for the ``projects`` identity row); every
    other section is optional. Completeness is validated only at apply."""
    record = repo.save_draft(
        ProjectId(project_id),
        name=draft.name,
        codename=draft.codename,
        config=draft.model_dump(),
    )
    return ProjectSummary.from_record(record)


@router.get("/{project_id}/draft", status_code=status.HTTP_200_OK)
def get_draft(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
) -> dict[str, Any]:
    """The project's current draft config. 404s distinguish an unknown
    project (``not_found``) from a project that has no draft yet
    (``no_draft``); the web store hydrates from defaults on either.

    YAML rendering is served by the stateless ``POST /api/v1/config/annotate``
    (which renders the *current* client config, not the persisted draft)."""
    repo.get_project(ProjectId(project_id))  # → 404 not_found if absent
    draft = repo.get_draft(ProjectId(project_id))
    if draft is None:
        raise DraftNotFoundError(str(project_id))
    return draft


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(project_id: UUID, request: Request) -> Response:
    """Delete a project and ALL its state — global rows (snapshots/runs/tasks),
    the per-project spatial DB, and on-disk artifacts. **Irreversible.**

    ``204`` on success, ``404`` if the project is unknown, ``409`` if a run is
    in flight. The backend orchestrates the cross-tier + filesystem cleanup."""
    request.app.state.backend.delete_project(ProjectId(project_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _build_apply_payload(
    snapshot: ConfigSnapshot, run_id: UUID, run_status: str
) -> dict[str, object]:
    # ``run_status`` comes from the runs table, whose CHECK constraint
    # matches the ``RunStatus`` literal; Pydantic re-validates at runtime.
    return ApplyResponse(
        project_id=snapshot.project_id,
        snapshot_id=snapshot.id,
        config_hash=snapshot.config_hash,
        config_version=snapshot.config_version,
        code_version=snapshot.code_version,
        run_id=run_id,
        status=cast("RunStatus", run_status),
    ).model_dump(mode="json")


def _apply_identity(config_hash: str, content_sha256: str | None) -> str:
    """Compose a stable identity hash for an apply request from the
    snapshot's ``config_hash`` AND the staged source-file's content
    fingerprint. When the sandbox is off (no content_sha256), the
    identity equals the config_hash so existing dev-mode semantics
    are unchanged.

    Stored on ``run.intent_json.identity_hash`` so ``find_in_flight``
    can compare full apply identity (Codex M6 review #14: two
    requests with the same source_path but different file bytes
    used to collide on the pre-staging config_hash and replay the
    old run)."""
    if content_sha256 is None:
        return config_hash
    return hashlib.sha256(f"{config_hash}|{content_sha256}".encode()).hexdigest()


def _parse_wait_seconds(prefer: str | None) -> float:
    """Parse the RFC 7240 ``Prefer: wait=N`` token. Returns 0.0 when
    absent or unparseable. Used by tests to block until the run
    terminates so polling isn't required for deterministic
    assertions."""
    if not prefer:
        return 0.0
    for tok in (t.strip() for t in prefer.split(",")):
        if tok.startswith("wait="):
            try:
                return max(0.0, min(300.0, float(tok.removeprefix("wait="))))
            except ValueError:
                return 0.0
    return 0.0


def _should_use_worker(deployment: Any) -> bool:
    """True when the apply should run in a separate worker process.

    A real DuckDB deployment with ``executor.apply_in_subprocess`` (default).
    MemoryBackend apps have no deployment → in-process. Tests that stub the
    loader chain in-process monkeypatch this to ``False`` (the stub can't cross
    a process boundary)."""
    return deployment is not None and deployment.executor.apply_in_subprocess


@router.post("/{project_id}/apply", status_code=status.HTTP_202_ACCEPTED)
async def apply(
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
        body_hash = hashlib.sha256(
            config.model_dump_json(by_alias=True).encode("utf-8")
        ).hexdigest()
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
        # ---- Phase 1: backend-free static validation + staging ----
        # Validate region kind / source_path / sandbox BEFORE any
        # DB mutation. With ``uploads_dir`` set, staging the file
        # here gives us a content fingerprint that the in-flight
        # check below folds into the apply identity (Codex M6
        # review #14: same path + different bytes used to collide
        # on the pre-staging config_hash).
        deployment = getattr(request.app.state, "deployment", None)
        paths = _resolve_paths(request, project_pid)
        static_apply = validate_static_apply_config(
            config,
            uploads_dir=paths.uploads_dir,
            uploads_max_size_bytes=paths.uploads_max_size_bytes,
            staging_dir=paths.staging_dir,
        )
        canonical_pop_params = static_apply.canonical_pop_params
        canonical_osm_params = static_apply.canonical_osm_params
        canonical_region_params = static_apply.canonical_region_params
        canonical_gtfs_params = static_apply.canonical_gtfs_params
        content_sha256 = static_apply.content_sha256

        # Apply identity = config_hash + content_sha256. When the
        # sandbox is off, content_sha256 is None and identity ==
        # config_hash (existing v1 dev-mode behavior). Same hash that
        # ``ProjectConfigRepository.create_snapshot`` computes, so the
        # in-flight comparison needs no new snapshot row.
        _canonical, config_hash = hash_project_config(config)
        request_identity = _apply_identity(config_hash, content_sha256)

        # The Phase-1 staging may have produced staged copies on
        # disk for the population raster AND (when configured) the
        # OSM PBF. Track both so non-owner exits below (in-flight
        # replay or 409 conflict) unlink everything we created
        # instead of leaving copies per retry. Codex M6 review #15
        # caught the original pop-only leak; M10.7.1 review extended
        # the staging to OSM, which extends the cleanup too.
        staged_paths = list(static_apply.staged_paths)

        def _cleanup_staged_copy() -> None:
            for path_str in staged_paths:
                try:
                    Path(path_str).unlink(missing_ok=True)
                except OSError:
                    # Best-effort — operator visibility comes through
                    # the staging dir's eventual TTL cleanup (v1.x).
                    pass

        def _existing_run_response(
            existing_run: Any, existing_snap: ConfigSnapshot
        ) -> Response:
            """Build the 202 response for "an apply is already in
            flight for this config". Pulled out so the pre-flight and
            post-open race paths share one response shape."""
            payload = _build_apply_payload(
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

        def _conflict(in_flight_run_id: Any, in_flight_identity: Any) -> None:
            """A same-project apply with a DIFFERENT identity is already in
            flight → 409. Drop our staged copy + idempotency reservation first.
            Shared by the Phase-2b pre-flight and Phase-3+4 race-loser paths."""
            _cleanup_staged_copy()
            if cache_key is not None:
                get_store(request).discard(cache_key)
            _log.info(
                "apply rejected for project %s: in-flight run %s holds a "
                "different config identity",
                project_pid,
                in_flight_run_id,
            )
            raise InFlightConfigConflictError(
                in_flight_run_id=str(in_flight_run_id),
                in_flight_config_hash=in_flight_identity,
                request_config_hash=request_identity,
            )

        def _fail_run_and_cleanup(label: str, exc: Exception) -> None:
            """Mark the owned run failed (best-effort) + unlink staged copies when
            a Phase-5 setup/spawn step raises before dispatch."""
            try:
                if run_row is not None:
                    backend.run.complete_run(
                        run_row.id,
                        status="failed",
                        completed_at=datetime.now(UTC),
                        error=f"{label}: {type(exc).__name__}: {exc}",
                    )
            except Exception:
                # The run strands ``pending`` until startup reconciliation;
                # the log line is the operator's only signal in the meantime.
                _log.warning(
                    "could not mark run %s failed after %s error",
                    run_row.id,
                    label,
                    exc_info=True,
                )
            _cleanup_staged_copy()

        # ---- Phase 2a: project identity immutability check -----
        # Per architecture "project codename/name are immutable
        # post-creation in v1" + DuckDB v1.x's UPDATE-on-FK-
        # referenced-parent block, codename/name CANNOT be changed
        # after a project has snapshots. Codex M6 review #27 caught
        # the prior layout: the API silently accepted a rename
        # request, opened a snapshot+run via open_apply_atomic, and
        # only failed in Phase 5's save_intent — stranding a run
        # that would never dispatch successfully on retry.
        # Now we reject up-front with 400, before any DB mutation.
        try:
            existing_project = repo.get_project(project_pid)
            if (
                existing_project.codename != config.codename
                or existing_project.name != config.name
            ):
                _cleanup_staged_copy()
                if cache_key is not None:
                    get_store(request).discard(cache_key)
                _log.info(
                    "apply rejected for project %s: codename/name are "
                    "immutable post-creation",
                    project_pid,
                )
                raise UnresolvableConfigError(
                    f"project {project_pid} already exists with "
                    f"codename={existing_project.codename!r} "
                    f"name={existing_project.name!r}; v1 treats these as "
                    "immutable post-creation. Reapply with the existing "
                    "values or create a new project."
                )
        except UnknownProjectError:
            # Brand-new project — open_apply_atomic will insert it.
            pass

        # ---- Phase 2b: in-flight check on the FULL identity ----
        # Different identity (config OR content) → 409 conflict.
        # Same identity → idempotent retry, return existing run.
        # Codex M6 review #9 ensured this happens before any DB
        # mutation; review #14 ensured the comparison includes the
        # staged file's content fingerprint.
        existing = backend.run.find_in_flight(project_pid, scenario_id=None)
        if existing is not None:
            existing_snap = repo.get_snapshot(existing.config_snapshot_id)
            # Every API-opened run writes ``identity_hash`` into
            # ``intent_json``; a missing field can only come from a
            # non-API direct repository caller and we have no way to
            # prove identity equivalence, so we deliberately let the
            # comparison miss and surface a 409. The project's
            # "no backwards compatibility / no version skew" posture
            # (CLAUDE.md) means there is no legacy in-flight row
            # shape we need to coddle. (Codex M6 review #19.)
            existing_identity = existing.intent_json.get("identity_hash")
            if existing_identity != request_identity:
                _conflict(existing.id, existing_identity)
            # Same identity → replay. Drop our staged copy; the
            # in-flight run already has its own staged file.
            _cleanup_staged_copy()
            return _existing_run_response(existing, existing_snap)

        # ---- Phase 3+4: atomic project + snapshot + ownership gate
        # ``open_apply_atomic`` folds find_in_flight, create_snapshot,
        # and the run INSERT into a single repository transaction.
        # If a concurrent applier already owns this project,
        # ``was_opened`` returns False AND no new snapshot is
        # written — Codex M6 review #23 caught the prior layout
        # where rejected race-losers persisted snapshot rows for
        # configs they never owned, polluting history and
        # consuming ``config_version`` unboundedly.
        run_row, snapshot, was_opened = backend.open_apply_atomic(
            project_pid,
            config,
            intent_json={
                "source": "api",
                "identity_hash": request_identity,
                "force_refresh": force_refresh,
            },
            scenario_id=None,
            created_by="api",
            code_version=code_version(),
            trace_context=request.headers.get("traceparent"),
        )
        if not was_opened:
            existing_snap = snapshot
            # See Phase-2 note: missing ``identity_hash`` never matches
            # a request_identity, by design.
            existing_identity = run_row.intent_json.get("identity_hash")
            if existing_identity != request_identity:
                _conflict(run_row.id, existing_identity)
            _cleanup_staged_copy()
            return _existing_run_response(run_row, existing_snap)

        # ---- Phase 5: run the apply (subprocess worker, or in-process) ----
        # was_opened=True: this request owns the new run. Process isolation is
        # the default for a real DuckDB deployment — the apply's heavy native
        # stack (DuckDB-spatial/GDAL/GEOS/PROJ/pyrosm/rasterio/Arrow) runs in a
        # separate process so a crash only fails this run, not the API. The
        # in-process path (MemoryBackend has no deployment; or the
        # ``apply_in_subprocess=False`` opt-out used by in-process stub tests)
        # keeps the legacy ``run_in_executor(orch.dispatch)`` flow.
        use_worker = _should_use_worker(deployment)
        if use_worker:
            assert deployment is not None
            # Release any cached project-DB handle so the worker can open the
            # project DB read-write exclusively (DuckDB is single-writer/file).
            backend.close_project_backend(project_pid)
            job = WorkerJob(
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
                artifact_dir=str(paths.artifact_root),
                cache_dir=str(paths.cache_root),
                staged_paths=list(staged_paths),
                code_version=code_version(),
                created_by="api",
                trace_context=request.headers.get("traceparent"),
                force_refresh=force_refresh,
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
            # In-process: open the project backend, resolve, build the DAG, and
            # mark the run running — then dispatch off the event loop below.
            # If anything before ``orch.prepare()`` fails, mark the run failed
            # inline so it doesn't strand pending.
            try:
                project_backend = backend.open_project_backend(project_pid)
                project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
                args = resolve_apply_args(
                    config,
                    project_backend,
                    uploads_dir=paths.uploads_dir,
                    uploads_max_size_bytes=paths.uploads_max_size_bytes,
                    staging_dir=paths.staging_dir,
                    canonical_pop_params=canonical_pop_params,
                    canonical_osm_params=canonical_osm_params,
                    canonical_region_params=canonical_region_params,
                    canonical_gtfs_params=canonical_gtfs_params,
                    population_cache_dir=paths.population_cache_dir,
                )
            except Exception as exc:
                _fail_run_and_cleanup("phase5_setup", exc)
                raise
            # The orchestrator owns the staged file from this point — it unlinks
            # it when the run reaches terminal status (Codex M6 review #16).
            cleanup_paths = [Path(path_str) for path_str in staged_paths]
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
                # Apply = ingest-only. Indicators run as a separate
                # ``indicator_only`` run (POST …/indicators/run).
                indicator_slugs=[],
                sources=args.sources,
                params_by_role=args.params_by_role,
                network_mode=args.network_mode,
                created_by="api",
                trace_context=request.headers.get("traceparent"),
                event_bus=request.app.state.event_bus,
                lineage_emitter=request.app.state.lineage_emitter,
                cleanup_paths_on_terminal=cleanup_paths,
                force_refresh=force_refresh,
            )
            run_row = orch.prepare(run_row=run_row)
    except Exception:
        if cache_key is not None:
            get_store(request).discard(cache_key)
        raise

    # ---- Dispatch + optional Prefer: wait ----
    # The run is always reachable via GET /runs/{id} regardless of when the HTTP
    # request returns; ``Prefer: wait=N`` only bounds how long we block for a
    # terminal status before returning the in-progress run.
    loop = asyncio.get_running_loop()
    wait_s = _parse_wait_seconds(request.headers.get("prefer"))
    final_status = run_row.status
    if use_worker:
        # The worker reports progress via its reader thread (which writes the
        # global DB). ``handle.wait`` is a blocking Event — await it OFF the
        # event loop so we never stall the API. On timeout the worker keeps
        # running and the caller polls.
        if wait_s > 0 and handle is not None:
            done = await loop.run_in_executor(None, handle.wait, wait_s)
            if done and handle.terminal_status is not None:
                final_status = handle.terminal_status
            else:
                try:
                    final_status = backend.run.get(run_row.id).status
                except Exception:
                    pass
    else:
        # In-process: run the synchronous dispatch off the event loop. Shield the
        # executor future from ``wait_for``'s on-timeout cancel so a short
        # ``Prefer: wait`` can't strand the run by cancelling a not-yet-started
        # future (Codex M6 review #6).
        dispatch_future = loop.run_in_executor(None, orch.dispatch)
        if wait_s > 0:
            try:
                terminal = await asyncio.wait_for(
                    asyncio.shield(dispatch_future), timeout=wait_s
                )
                final_status = terminal.status
            except TimeoutError:
                pass

    payload = _build_apply_payload(snapshot, run_row.id, final_status)
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "content-type": "application/json",
        "Location": f"/api/v1/runs/{run_row.id}",
    }
    # Only claim the preference was honored when the run actually reached a
    # terminal status within the window — a timed-out wait can leave the
    # status "pending" (worker path) as well as "running" (RFC 7240).
    if wait_s > 0 and final_status in _TERMINAL_STATUSES:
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
def list_snapshots(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    limit: int = Query(default=50, ge=1, le=200),
    page_token: str | None = Query(default=None),
) -> PageEnvelope[SnapshotSummary]:
    snapshots = repo.list_snapshots(ProjectId(project_id))  # newest-first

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
def get_snapshot(
    project_id: UUID,
    snapshot_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
) -> Response:
    snapshot = repo.get_snapshot(ConfigSnapshotId(snapshot_id))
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
