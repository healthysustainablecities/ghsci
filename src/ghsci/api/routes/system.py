"""``/api/v1/system`` endpoints — storage overview + system-wide cleanup.

Settings → Maintenance back-end. Routes stay thin: they resolve the backend +
(optional) deployment off ``app.state`` and delegate to ``maintenance_service``.

Every mutation refuses with **409** (``ProjectInUseError`` → ``project_in_use_handler``)
while *any* run is in flight — clearing the shared download cache or scratch out from
under a running apply, or factory-resetting mid-run, would corrupt state. The guard is
``RunRepository.find_any_in_flight``; ``factory_reset`` re-checks it inside the backend
for defence-in-depth.

Per-project "reset data" is **not** here — it lives next to ``delete_project`` in
``routes/projects.py`` (it is project-scoped, ``POST /projects/{id}/reset``).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response, status

from ghsci.api import maintenance_service
from ghsci.api.dependencies import get_db_gate
from ghsci.api.maintenance_service import StorageUsage
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.project_config import ProjectInUseError

router = APIRouter(prefix="/api/v1/system", tags=["system"])


def _deployment(request: Request) -> Any:
    # A test app with no bound deployment has no deployment — the service treats
    # None as "no filesystem roots" (zero usage / no-op clears).
    return getattr(request.app.state, "deployment", None)


def _guard_no_runs_in_flight(backend: GlobalBackend) -> None:
    """Raise ``ProjectInUseError`` (→ 409) if any run is in flight, so a
    system-wide cleanup never runs concurrently with an apply/indicator run."""
    inflight = backend.run.find_any_in_flight()
    if inflight is not None:
        raise ProjectInUseError(str(inflight.project_id))


@router.get("/storage", status_code=status.HTTP_200_OK)
def get_storage_usage(request: Request) -> StorageUsage:
    """Disk footprint per category (downloads, artifacts, project DBs, global
    DB, scratch, uploads). Read-only; powers the Maintenance overview.

    Pure filesystem walk (no DuckDB, so no ``_GLOBAL_LOCK``) — stays a sync
    ``def`` in Starlette's threadpool; tracked under the separate non-DB
    blocking-I/O audit, not the DB gate."""
    return maintenance_service.storage_usage(_deployment(request))


@router.delete("/cache", status_code=status.HTTP_204_NO_CONTENT)
async def clear_download_cache(request: Request) -> Response:
    """Clear the cross-project Tier-1 download cache (OSM extracts, population
    rasters, GTFS, geocoding). Forces a fresh re-download on the next apply.
    ``204`` on success, ``409`` if any run is in flight. Irreversible."""
    backend = request.app.state.backend
    # Gate the DB in-flight guard only; the filesystem clear is not DB work and
    # must not hold a DB execution slot.
    await get_db_gate(request).run(
        lambda: _guard_no_runs_in_flight(backend), label="system:guard"
    )
    maintenance_service.clear_downloads(_deployment(request))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/scratch", status_code=status.HTTP_204_NO_CONTENT)
async def clear_scratch(request: Request) -> Response:
    """Clear temporary/scratch files (orphaned run staging + worker logs). No
    canonical data lost. ``204`` on success, ``409`` if any run is in flight."""
    backend = request.app.state.backend
    await get_db_gate(request).run(
        lambda: _guard_no_runs_in_flight(backend), label="system:guard"
    )
    maintenance_service.clear_scratch(_deployment(request))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/indicator-results", status_code=status.HTTP_204_NO_CONTENT)
async def clear_all_indicator_results(request: Request) -> Response:
    """Delete ALL indicator results across every project (features + config kept).
    Lets you recompute indicators system-wide without re-ingesting. ``204`` on
    success, ``409`` if any run is in flight."""
    backend = request.app.state.backend

    def _clear() -> None:
        _guard_no_runs_in_flight(backend)  # under the slot: no run can start between
        backend.delete_all_indicator_results()

    await get_db_gate(request).run(_clear, label="system:clear-indicator-results")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/reset", status_code=status.HTTP_204_NO_CONTENT)
async def factory_reset(request: Request) -> Response:
    """**Factory reset** — delete ALL projects, databases, caches and downloads,
    returning the system to first-run state. ``204`` on success, ``409`` if any
    run is in flight. Irreversible; the web UI gates this behind type-to-confirm."""
    backend = request.app.state.backend
    deployment = _deployment(request)

    def _reset() -> None:
        # Destructive, must be exclusive: drop all DBs then wipe dirs under one
        # execution slot so nothing interleaves. (DB drops + FS deletion are
        # interleaved inside the service; can't cleanly split the FS part out.)
        _guard_no_runs_in_flight(backend)
        maintenance_service.factory_reset(backend, deployment)

    await get_db_gate(request).run(_reset, label="system:factory-reset")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
