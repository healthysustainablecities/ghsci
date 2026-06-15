"""Run-launch helpers shared by the apply + indicator-run routes.

The filesystem paths, the worker-vs-in-process decision, and the dispatch +
``Prefer: wait`` mechanics live here so neither route imports the other
(``indicators.py`` used to reach into ``projects.py`` for these). The route
keeps the route-specific bits (response shape, WorkerJob/Orchestrator setup);
this module owns the shared launch mechanics.
"""

from __future__ import annotations

import asyncio
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import Request

from ghsci.storage.ids import ProjectId

TERMINAL_STATUSES = frozenset({"succeeded", "partial_success", "failed", "cancelled"})


@dataclass(frozen=True)
class ApplyPaths:
    """Every deployment-derived filesystem location the apply/indicator path
    needs, resolved once per request. With no deployment bound (MemoryBackend /
    tests that wire a backend directly via ``create_app(backend)``), the OS
    tempdir stands in and uploads/staging are disabled.

    - ``scratch_root``: parent under which the orchestrator materializes a
      per-run scratch subdirectory inside ``prepare()``. No filesystem I/O here.
    - ``artifact_root``: durable per-project root for loader-emitted files
      referenced from canonical rows; survives scratch TTL cleanup.
    - ``population_cache_dir``: shared across projects so the (large)
      per-country/tile population download happens once; the subprocess worker
      derives the same via ``deployment.cache.dir_for``.
    """

    uploads_dir: Path | None
    uploads_max_size_bytes: int | None
    staging_dir: Path | None
    population_cache_dir: Path
    gtfs_cache_dir: Path
    cache_root: Path
    scratch_root: Path
    artifact_root: Path


def resolve_paths(request: Request, project_id: ProjectId) -> ApplyPaths:
    """Resolve the per-request filesystem locations from the bound deployment
    (or the OS tempdir + disabled uploads when no deployment is bound)."""
    deployment = getattr(request.app.state, "deployment", None)
    if deployment is None:
        tmp = Path(tempfile.gettempdir())
        return ApplyPaths(
            uploads_dir=None,
            uploads_max_size_bytes=None,
            staging_dir=None,
            population_cache_dir=Path("data") / "cache" / "population",
            gtfs_cache_dir=Path("data") / "cache" / "gtfs",
            cache_root=Path("data") / "cache",
            scratch_root=tmp / "ghsci-scratch",
            artifact_root=tmp / "ghsci-artifacts" / str(project_id),
        )
    data_dir = Path(deployment.storage.data_dir)
    return ApplyPaths(
        uploads_dir=deployment.storage.uploads_dir,
        uploads_max_size_bytes=deployment.storage.uploads_max_size_bytes,
        staging_dir=data_dir / "staging",
        population_cache_dir=deployment.cache.dir_for("population"),
        gtfs_cache_dir=deployment.cache.dir_for("gtfs"),
        # Cross-project Tier-1 cache root (``cache.dir``); each loader namespaces
        # under it (``cache.dir/osm`` etc.). ``cache.enabled=False`` disables
        # caching globally; loaders fall back to recompute when this is unused.
        cache_root=deployment.cache.dir,
        scratch_root=data_dir / "scratch",
        artifact_root=data_dir / "artifacts" / str(project_id),
    )


def should_use_worker(deployment: Any) -> bool:
    """Whether the run dispatches in a separate worker process.

    Production — a real DuckDB deployment with ``executor.apply_in_subprocess``
    (the default) — ALWAYS uses the subprocess worker: the apply's heavy native
    stack (DuckDB-spatial/GDAL/GEOS/PROJ/pyrosm/rasterio/Arrow) runs in its own
    process so a crash only fails that run, not the API. The in-process path is a
    TEST/DEV seam only — MemoryBackend apps have no deployment, and
    loader-chain-stub tests set ``apply_in_subprocess=False`` (the stub can't
    cross a process boundary)."""
    return deployment is not None and deployment.executor.apply_in_subprocess


def parse_wait_seconds(prefer: str | None) -> float:
    """Parse the RFC 7240 ``Prefer: wait=N`` token. Returns 0.0 when absent or
    unparseable. Used (notably by tests) to block until the run terminates so
    polling isn't required for deterministic assertions."""
    if not prefer:
        return 0.0
    for tok in (t.strip() for t in prefer.split(",")):
        if tok.startswith("wait="):
            try:
                return max(0.0, min(300.0, float(tok.removeprefix("wait="))))
            except ValueError:
                return 0.0
    return 0.0


async def dispatch_and_wait(
    *,
    run_row: Any,
    use_worker: bool,
    handle: Any,
    orch: Any,
    backend: Any,
    wait_s: float,
) -> str:
    """Dispatch the prepared run off the event loop and optionally block up to
    ``wait_s`` seconds for a terminal status (RFC 7240 ``Prefer: wait``).

    Returns the final run status — which may still be pending/running on a
    timed-out wait; the run is always reachable via ``GET /runs/{id}``. Worker
    path: await the handle's blocking Event OFF the event loop, then re-read the
    run row if it didn't report terminal. In-process path: shield the executor
    future so a short wait can't strand the run by cancelling a not-yet-started
    dispatch (Codex M6 review #6).
    """
    loop = asyncio.get_running_loop()
    final_status: str = run_row.status
    if use_worker:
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
        dispatch_future = loop.run_in_executor(None, orch.dispatch)
        if wait_s > 0:
            try:
                terminal = await asyncio.wait_for(
                    asyncio.shield(dispatch_future), timeout=wait_s
                )
                final_status = terminal.status
            except TimeoutError:
                pass
    return final_status


__all__ = [
    "TERMINAL_STATUSES",
    "ApplyPaths",
    "dispatch_and_wait",
    "parse_wait_seconds",
    "resolve_paths",
    "should_use_worker",
]
