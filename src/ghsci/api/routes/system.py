"""``/api/v1/system`` endpoints — storage overview + system-wide cleanup.

Settings → Maintenance back-end. Routes stay thin: they resolve the backend +
(optional) deployment off ``app.state`` and delegate to ``maintenance_service``.

Every mutation refuses with **409** (``ProjectInUseError`` → ``project_in_use_handler``)
while *any* workflow is live — clearing the shared download cache or scratch out from
under a running apply, or factory-resetting mid-run, would corrupt state. The guard is
``api.project_db.assert_not_busy`` with no project id, i.e. the system-wide question
asked of the control plane.

Per-project "reset data" is **not** here — it lives next to ``delete_project`` in
``routes/projects.py`` (it is project-scoped, ``POST /projects/{id}/reset``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import anyio
from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ghsci.api import maintenance_service
from ghsci.api.auth_dependencies import require_recent_admin_gate
from ghsci.api.dependencies import exclusive_maintenance_endpoint, get_db_gate
from ghsci.api.maintenance_service import StorageUsage
from ghsci.api.project_db import assert_not_busy

router = APIRouter(prefix="/api/v1/system", tags=["system"])

#: The drain probe, mounted WITHOUT the admin gate the rest of this router
#: carries — see ``get_admission_state`` for why it cannot be authenticated.
admission_router = APIRouter(prefix="/api/v1/system", tags=["system"])

_RECENT_ADMIN = Depends(require_recent_admin_gate)


def _deployment(request: Request) -> Any:
    # A test app with no bound deployment has no deployment — the service treats
    # None as "no filesystem roots" (zero usage / no-op clears).
    return getattr(request.app.state, "deployment", None)


def _plane(request: Request) -> Any | None:
    return getattr(request.app.state, "control_plane", None)


class AdmissionState(BaseModel):
    """``GET /system/admission`` — the deploy drain's view of this process."""

    model_config = ConfigDict(extra="forbid")

    blocked: bool
    """The admission marker is present, so new mutating work is being refused."""

    shared_lease_count: int
    """Mutating requests still in flight. The deploy waits for zero."""

    idle: bool
    marker_path: str | None
    """Where the marker is looked for. Reported so an operator can tell "not
    blocked" from "configured to look somewhere else", which otherwise present
    identically."""


class WorkerResourceState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    project_id: str | None
    pid: int
    rss_bytes: int
    scratch_bytes: int
    heartbeat_age_s: float | None
    termination_reason: str | None


class WorkerCapacityState(BaseModel):
    """Locally measured apply capacity and active worker resource usage."""

    model_config = ConfigDict(extra="forbid")

    configured_max: int
    memory_derived_max: int | None
    scratch_derived_max: int | None
    effective_max: int
    live_workers: int
    available_slots: int
    total_memory_bytes: int
    scratch_free_bytes: int
    host_memory_reserve_bytes: int
    worker_memory_limit_bytes: int
    worker_scratch_limit_bytes: int
    rollout_mode: str
    workers: list[WorkerResourceState]


@admission_router.get("/admission", status_code=status.HTTP_200_OK)
def get_admission_state(request: Request) -> AdmissionState:
    """Read-only. The deploy script polls this until ``shared_lease_count``
    reaches zero before switching the release symlink.

    Why an endpoint and not a CLI: the lease count lives in this process's
    memory, and a separate process cannot read it. This is also why the barrier
    assumes a single-worker Uvicorn — which the architecture already requires,
    the API being the sole writer of the global database.

    Deliberately not gated by the DB gate: it touches no database, and it must
    keep answering precisely when the database is busy or wedged.

    **And deliberately not gated by auth either**, which is why it sits on its
    own router rather than the admin-gated one beside it. `switch.sh` runs on
    the box with no session and no credential, so under
    ``GHSCI_AUTH__MODE=enforced`` this route answered 401, `curl -f` failed, and
    the drain treated a perfectly healthy API as *unreachable*: it skipped the
    lease count AND the `blocked` assertion that proves the API can see the
    admission marker, then stopped services on the worker-process signal alone.
    Silently — the log said "API is not answering". Every deploy after the
    hpc4ai cutover ran with the barrier half-off.

    The alternative, minting a deploy credential, buys nothing here: the
    response carries no user or project data — a boolean, a count, and this
    deployment's own marker path — which is the same class of operational
    signal ``/health`` already serves unauthenticated. Loopback-only would be
    the tighter rule but cannot be expressed reliably: nginx proxies every real
    request from 127.0.0.1 too, so the API cannot tell the deploy script from
    the internet without trusting a forwarded header."""
    coordinator = getattr(request.app.state, "maintenance", None)
    marker = getattr(request.app.state, "admission_marker_path", None)
    if coordinator is None:
        return AdmissionState(
            blocked=False, shared_lease_count=0, idle=True, marker_path=None
        )
    return AdmissionState(
        blocked=coordinator.admission_blocked,
        shared_lease_count=coordinator.shared_lease_count,
        idle=coordinator.idle,
        marker_path=str(marker) if marker is not None else None,
    )


@router.get("/capacity", status_code=status.HTTP_200_OK)
def get_worker_capacity(request: Request) -> WorkerCapacityState:
    """Admin-only, DB-independent worker budgets and live consumption.

    This is deliberately local and dependency-free: it remains useful during a
    database incident and can feed either the built-in UI or ordinary polling.
    """
    import psutil

    from ghsci.orchestration.resource_budget import (
        available_storage_bytes,
        effective_apply_capacity,
        memory_capacity,
        scratch_capacity,
    )

    deployment = _deployment(request)
    supervisor = getattr(request.app.state, "worker_supervisor", None)
    if deployment is None:
        return WorkerCapacityState(
            configured_max=0,
            memory_derived_max=None,
            scratch_derived_max=None,
            effective_max=0,
            live_workers=0,
            available_slots=0,
            total_memory_bytes=int(psutil.virtual_memory().total),
            scratch_free_bytes=0,
            host_memory_reserve_bytes=0,
            worker_memory_limit_bytes=0,
            worker_scratch_limit_bytes=0,
            rollout_mode="configured",
            workers=[],
        )
    executor = deployment.executor
    live = supervisor.live_count() if supervisor is not None else 0
    snapshots = supervisor.snapshots() if supervisor is not None else []
    total = int(psutil.virtual_memory().total)
    derived = memory_capacity(
        total_memory_bytes=total,
        reserve_bytes=executor.host_memory_reserve_bytes,
        worker_limit_bytes=executor.worker_memory_limit_bytes,
    )
    scratch_free = available_storage_bytes(
        Path(deployment.storage.data_dir) / "scratch"
    )
    scratch_derived = scratch_capacity(
        free_bytes=scratch_free,
        worker_limit_bytes=executor.worker_scratch_limit_bytes,
        live_workers=live,
        live_allocated_bytes=tuple(
            int(snapshot["scratch_bytes"]) for snapshot in snapshots
        ),
    )
    effective = effective_apply_capacity(
        configured_max=executor.max_concurrent_applies,
        total_memory_bytes=total,
        reserve_bytes=executor.host_memory_reserve_bytes,
        worker_limit_bytes=executor.worker_memory_limit_bytes,
        scratch_free_bytes=scratch_free,
        worker_scratch_limit_bytes=executor.worker_scratch_limit_bytes,
        live_workers=live,
        live_scratch_bytes=tuple(
            int(snapshot["scratch_bytes"]) for snapshot in snapshots
        ),
    )
    return WorkerCapacityState(
        configured_max=executor.max_concurrent_applies,
        memory_derived_max=derived,
        scratch_derived_max=scratch_derived,
        effective_max=effective,
        live_workers=live,
        available_slots=max(0, effective - live),
        total_memory_bytes=total,
        scratch_free_bytes=scratch_free,
        host_memory_reserve_bytes=executor.host_memory_reserve_bytes,
        worker_memory_limit_bytes=executor.worker_memory_limit_bytes,
        worker_scratch_limit_bytes=executor.worker_scratch_limit_bytes,
        rollout_mode=executor.network_backend_rollout_mode,
        workers=snapshots,
    )


@router.get("/storage", status_code=status.HTTP_200_OK)
def get_storage_usage(request: Request) -> StorageUsage:
    """Disk footprint per category (downloads, artifacts, project DBs, global
    DB, scratch, uploads). Read-only; powers the Maintenance overview.

    Pure filesystem walk (no DuckDB, so no ``_GLOBAL_LOCK``) — stays a sync
    ``def`` in Starlette's threadpool; tracked under the separate non-DB
    blocking-I/O audit, not the DB gate."""
    return maintenance_service.storage_usage(_deployment(request))


@router.delete(
    "/cache",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[_RECENT_ADMIN],
)
@exclusive_maintenance_endpoint
async def clear_download_cache(request: Request) -> Response:
    """Clear the cross-project Tier-1 download cache (OSM extracts, population
    rasters, GTFS, geocoding). Forces a fresh re-download on the next apply.
    ``204`` on success, ``409`` if any workflow is live. Irreversible."""
    # No DB gate: neither half of this touches DuckDB any more. The guard reads
    # the SQLite control plane and the clear is filesystem work, so spending a
    # DuckDB execution slot on it would only let a wedged DuckDB block a cleanup
    # that never opens it.
    async with request.app.state.maintenance.exclusive():
        assert_not_busy(request)
        await anyio.to_thread.run_sync(
            maintenance_service.clear_downloads, _deployment(request)
        )
        plane = _plane(request)
        deployment = _deployment(request)
        if plane is not None and deployment is not None:
            plane.cache_catalog.forget_payloads_under(
                str(Path(deployment.cache.dir).resolve())
            )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/scratch",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[_RECENT_ADMIN],
)
@exclusive_maintenance_endpoint
async def clear_scratch(request: Request) -> Response:
    """Clear temporary/scratch files (orphaned run staging + worker logs). No
    canonical data lost. ``204`` on success, ``409`` if any workflow is live."""
    async with request.app.state.maintenance.exclusive():
        assert_not_busy(request)
        await anyio.to_thread.run_sync(
            maintenance_service.clear_scratch, _deployment(request)
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/indicator-results",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[_RECENT_ADMIN],
)
@exclusive_maintenance_endpoint
async def clear_all_indicator_results(request: Request) -> Response:
    """Delete ALL indicator results across every project (features + config kept).
    Lets you recompute indicators system-wide without re-ingesting. ``204`` on
    success, ``409`` if any workflow is live."""
    backend = request.app.state.backend

    def _clear() -> None:
        assert_not_busy(request)  # under the slot
        backend.delete_all_indicator_results()
        plane = _plane(request)
        if plane is not None:
            now = datetime.now(UTC)
            for project in backend.project_config.list_projects():
                plane.phase_output.invalidate_current(
                    str(project.id),
                    "",
                    "indicator_computation",
                    now=now,
                    reason="results_deleted",
                )

    async with request.app.state.maintenance.exclusive():
        await get_db_gate(request).run(_clear, label="system:clear-indicator-results")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/projects/{project_id}/reclaim",
    dependencies=[_RECENT_ADMIN],
    responses={200: {"model": maintenance_service.ProjectReclaimReport}},
)
@exclusive_maintenance_endpoint
async def reclaim_project_space(
    request: Request,
    project_id: UUID,
    dry_run: bool = True,
    compact: bool = True,
) -> Response:
    """Reclaim one project's disk: retention-prune result history (published
    generation members + the newest set per key + running sets survive),
    delete stale tile generations, and — unless ``dry_run`` — compact the
    database file. The dry run (the default) returns identical counts while
    touching nothing. ``409`` while any workflow is live."""
    backend = request.app.state.backend
    plane = _plane(request)

    def _reclaim(*, dry: bool) -> maintenance_service.ProjectReclaimReport:
        assert_not_busy(request, project_id)  # under the slot
        return maintenance_service.reclaim_project_space(
            backend, plane, project_id, dry_run=dry, compact=False
        )

    async with request.app.state.maintenance.exclusive():
        report = await get_db_gate(request).run(
            lambda: _reclaim(dry=dry_run), label="system:reclaim"
        )
        if not dry_run and compact:
            from ghsci.storage.ids import ProjectId

            # Compaction manages its own exclusive file claim and closes the
            # cached backend itself; it runs OUTSIDE the DB gate — it is file
            # I/O plus a scratch connection, not a gated-connection operation.
            before, after = await anyio.to_thread.run_sync(
                backend.compact_project_storage, ProjectId(project_id)
            )
            report = report.model_copy(
                update={"db_bytes_before": before, "db_bytes_after": after}
            )
    return JSONResponse(report.model_dump(mode="json"))


class FactoryResetRequest(BaseModel):
    """Server-enforced acknowledgement for the deployment-wide data wipe."""

    model_config = ConfigDict(extra="forbid")

    confirm: Literal["DELETE EVERYTHING"]


@router.post(
    "/reset",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[_RECENT_ADMIN],
)
@exclusive_maintenance_endpoint
async def factory_reset(body: FactoryResetRequest, request: Request) -> Response:
    """**Online factory reset** — logically reset the running deployment to first-run
    state: purge all global rows (schema + the global DB *file* retained), strictly
    clear the managed filesystem roots (downloads, scratch, staging, artifacts, project
    DBs, uploads, lineage). Physical deletion of the global DB file is the separate
    offline command.

    Nothing is re-seeded. Templates are packaged code rather than project rows, so a
    reset deployment offers the same catalog it always did — there is no fixture to
    restore, and no unowned row to recreate.

    ``204`` on success; ``409`` if any workflow is live; ``409``
    ``maintenance_unsafe_configuration`` if a target fails path validation (no state
    changed); ``500`` ``maintenance_cleanup_failed`` if cleanup didn't converge
    (partially complete, safe to retry). Idempotent.

    The route owns coordination: it holds the **exclusive** maintenance lease for the
    whole operation (new mutations → 503) and phases the DB gate so the minutes-long
    filesystem cleanup runs OUTSIDE the gate (keeping the watchdog's DB probe live).

    The exact confirmation phrase is validated by this API, not only by the SPA:
    direct HTTP clients face the same irreversible-action boundary."""
    del body  # validation is the control; the phrase must never enter logs
    backend = request.app.state.backend
    deployment = _deployment(request)
    gate = get_db_gate(request)
    coordinator = request.app.state.maintenance

    # Build + validate the manifest BEFORE any mutation (→ MaintenanceSafetyError).
    resolved_targets: list[Any] = []
    if deployment is not None:
        resolved_targets = maintenance_service.validate_reset_manifest(
            maintenance_service.build_reset_manifest(
                deployment, operation="factory_reset"
            ),
            deployment,
        )

    async with coordinator.exclusive():
        # Phase 1 — DB gate: in-flight guard + logical purge, then release the gate.
        def _guarded_purge() -> None:
            assert_not_busy(request)  # under the slot
            backend.purge_global_state()

        await gate.run(_guarded_purge, label="system:purge-global-state")

        # Phase 2 — OUTSIDE the DB gate: strict filesystem cleanup (may take minutes).
        # Off the event loop (a threadpool), but NOT holding a DB slot, so the
        # watchdog's DB probe stays responsive throughout.
        await anyio.to_thread.run_sync(
            maintenance_service.clear_online_filesystem_targets, resolved_targets
        )

        # The cache payload root was cleared in phase 2; forget its validators
        # and manifests in the SQLite control plane before admitting new work.
        # Otherwise a post-reset ordinary run could try to reconstruct a now-
        # missing historical OSM object from a stale pinned checksum.
        plane = _plane(request)
        if deployment is not None and plane is not None:
            plane.cache_catalog.forget_payloads_under(
                str(Path(deployment.cache.dir).resolve())
            )
        if plane is not None:
            # The isolation records live in the control plane, which this
            # ONLINE reset keeps as a file (only the offline reset removes it),
            # so they need an explicit logical purge (§7.2). Left behind they
            # would describe projects that no longer exist — and a legacy
            # mapping is a statement that some owner may read a path.
            plane.isolation.purge_all_isolation_records()
            # Same reasoning for the measured per-account footprint: the files
            # it counted were deleted moments ago, so a surviving row would have
            # the administration console report "4.2 GB, measured 14:32" for an
            # account that now holds nothing. A confident wrong number carrying
            # a plausible timestamp is worse than no number at all.
            plane.user_usage.purge_all()

    return Response(status_code=status.HTTP_204_NO_CONTENT)
