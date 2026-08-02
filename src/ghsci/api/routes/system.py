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

from datetime import UTC, datetime
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Body, Request, Response, status
from pydantic import BaseModel, ConfigDict

from ghsci.api import maintenance_service
from ghsci.api.dependencies import get_db_gate
from ghsci.api.errors import MaintenanceCleanupError
from ghsci.api.maintenance_service import StorageUsage
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.project_config import ProjectInUseError

router = APIRouter(prefix="/api/v1/system", tags=["system"])


def _deployment(request: Request) -> Any:
    # A test app with no bound deployment has no deployment — the service treats
    # None as "no filesystem roots" (zero usage / no-op clears).
    return getattr(request.app.state, "deployment", None)


def _plane(request: Request) -> Any | None:
    return getattr(request.app.state, "control_plane", None)


def _guard_no_runs_in_flight(backend: GlobalBackend, plane: Any | None = None) -> None:
    """Raise ``ProjectInUseError`` (→ 409) if any run is in flight, so a
    system-wide cleanup never runs concurrently with live work. Checks both
    the frozen legacy ledger and the workflow control plane — workflow phases
    never create legacy run rows, so the ledger alone is blind to them."""
    inflight = backend.run.find_any_in_flight()
    if inflight is not None:
        raise ProjectInUseError(str(inflight.project_id))
    if plane is not None:
        active = plane.workflow.list_non_terminal_workflows()
        if active:
            raise ProjectInUseError(str(active[0].project_id))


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


@router.get("/admission", status_code=status.HTTP_200_OK)
def get_admission_state(request: Request) -> AdmissionState:
    """Read-only. The deploy script polls this until ``shared_lease_count``
    reaches zero before switching the release symlink.

    Why an endpoint and not a CLI: the lease count lives in this process's
    memory, and a separate process cannot read it. This is also why the barrier
    assumes a single-worker Uvicorn — which the architecture already requires,
    the API being the sole writer of the global database.

    Deliberately not gated by the DB gate: it touches no database, and it must
    keep answering precisely when the database is busy or wedged."""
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
        lambda: _guard_no_runs_in_flight(backend, _plane(request)), label="system:guard"
    )
    maintenance_service.clear_downloads(_deployment(request))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/scratch", status_code=status.HTTP_204_NO_CONTENT)
async def clear_scratch(request: Request) -> Response:
    """Clear temporary/scratch files (orphaned run staging + worker logs). No
    canonical data lost. ``204`` on success, ``409`` if any run is in flight."""
    backend = request.app.state.backend
    await get_db_gate(request).run(
        lambda: _guard_no_runs_in_flight(backend, _plane(request)), label="system:guard"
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
        _guard_no_runs_in_flight(backend, _plane(request))  # under the slot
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

    await get_db_gate(request).run(_clear, label="system:clear-indicator-results")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class FactoryResetRequest(BaseModel):
    """Optional body for ``POST /system/reset``. An omitted body means
    ``reseed_builtin_examples=True`` (back-compat with body-less callers)."""

    model_config = ConfigDict(extra="forbid")

    reseed_builtin_examples: bool = True


@router.post("/reset", status_code=status.HTTP_204_NO_CONTENT)
async def factory_reset(
    request: Request,
    body: Annotated[FactoryResetRequest | None, Body()] = None,
) -> Response:
    """**Online factory reset** — logically reset the running deployment to first-run
    state: purge all global rows (schema + the global DB *file* retained), strictly
    clear the managed filesystem roots (downloads, scratch, staging, artifacts, project
    DBs, uploads, lineage), and re-seed built-in examples unless the body opts out.
    Physical deletion of the global DB file is the separate offline command.

    ``204`` on success; ``409`` if a run is in flight; ``409``
    ``maintenance_unsafe_configuration`` if a target fails path validation (no state
    changed); ``500`` ``maintenance_cleanup_failed`` if cleanup/reseed didn't converge
    (partially complete, safe to retry). Idempotent.

    The route owns coordination: it holds the **exclusive** maintenance lease for the
    whole operation (new mutations → 503) and phases the DB gate so the minutes-long
    filesystem cleanup runs OUTSIDE the gate (keeping the watchdog's DB probe live)."""
    reseed = True if body is None else body.reseed_builtin_examples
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
            _guard_no_runs_in_flight(backend, _plane(request))  # under the slot
            backend.purge_global_state()

        await gate.run(_guarded_purge, label="system:purge-global-state")

        # Phase 2 — OUTSIDE the DB gate: strict filesystem cleanup (may take minutes).
        # Off the event loop (a threadpool), but NOT holding a DB slot, so the
        # watchdog's DB probe stays responsive throughout.
        await anyio.to_thread.run_sync(
            maintenance_service.clear_online_filesystem_targets, resolved_targets
        )

        # Phase 3 — DB gate: optional strict example reseed.
        if reseed:
            await gate.run(
                lambda: _strict_reseed(backend), label="system:reseed-examples"
            )

    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _strict_reseed(backend: GlobalBackend, plane: Any | None = None) -> None:
    """Strictly re-seed built-in examples; a failure to converge is reported as a
    cleanup failure (the reset is safe to retry)."""
    from ghsci.api.builtin_examples import reconcile_builtin_examples

    try:
        reconcile_builtin_examples(backend, plane, strict=True)
    except Exception as exc:  # noqa: BLE001 - surface as a clean, retryable problem
        raise MaintenanceCleanupError(["examples"]) from exc
