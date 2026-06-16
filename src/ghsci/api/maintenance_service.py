"""System maintenance + cleanup service (the ``/api/v1/system`` workflow).

Module-level functions in the established service-layer style (mirrors
``apply_service`` / ``region_service`` / ``layers_service``): the route stays thin and
delegates here. This module owns the **filesystem** cleanups — the cross-project
download cache (``cache.dir``) and the scratch dir — plus the storage-usage walk. The
**DB-bearing** teardowns (``reset_project`` / ``delete_all_projects``) live on the
backend, which already owns per-project DB + artifact filesystem cleanup (see
``DuckdbBackend.delete_project``); ``factory_reset`` here composes the backend
``delete_all_projects`` with the cross-project fs clears (the full "factory reset").

Filesystem ops are meaningful only on a real (DuckDB) deployment. MemoryBackend / test
apps have no ``deployment`` (the apply route reads ``getattr(app.state, "deployment",
None)``), so every fs function treats ``deployment is None`` as "no roots": usage is
zero and clears are no-ops rather than crashing.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from ghsci.settings.deployment import DeploymentConfig


class StorageCategory(BaseModel):
    """One on-disk category in the storage-usage overview."""

    model_config = ConfigDict(extra="forbid")

    key: str
    label: str
    bytes: int


class StorageUsage(BaseModel):
    """Disk footprint per category — powers Settings → Maintenance "Storage"."""

    model_config = ConfigDict(extra="forbid")

    categories: list[StorageCategory]
    total_bytes: int


def _dir_size(path: Path) -> int:
    """Total size in bytes of ``path`` (a file or directory tree). Missing
    paths and unreadable entries contribute 0 — sizing is best-effort and must
    never raise (it powers a GET). Symlinks are not followed (avoid double
    counting / escaping the tree)."""
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for child in path.rglob("*"):
        try:
            if child.is_file() and not child.is_symlink():
                total += child.stat().st_size
        except OSError:
            continue
    return total


def storage_usage(deployment: DeploymentConfig | None) -> StorageUsage:
    """Disk footprint of every disposable + canonical data category. Returns an
    empty/zero report when there is no deployment (MemoryBackend / tests)."""
    if deployment is None:
        return StorageUsage(categories=[], total_bytes=0)
    storage = deployment.storage
    data_dir = Path(storage.data_dir)
    specs: list[tuple[str, str, Path]] = [
        ("downloads", "Downloaded sources", Path(deployment.cache.dir)),
        ("artifacts", "Derived artifacts", data_dir / "artifacts"),
        ("project_dbs", "Project databases", Path(storage.project_db_dir)),
        ("global_db", "Global database", Path(storage.global_db_path)),
        ("scratch", "Temporary files", data_dir / "scratch"),
        ("uploads", "Uploaded files", data_dir / "uploads"),
    ]
    categories: list[StorageCategory] = []
    total = 0
    for key, label, path in specs:
        size = _dir_size(path)
        total += size
        categories.append(StorageCategory(key=key, label=label, bytes=size))
    return StorageUsage(categories=categories, total_bytes=total)


def _clear_dir_contents(root: Path) -> None:
    """Remove every child of ``root`` (files + subtrees), then leave ``root``
    existing but empty. ``ignore_errors`` / swallowed ``OSError`` mirror
    ``delete_project``'s teardown — a locked or already-gone child must not
    abort the sweep (the clears are idempotent, safe to re-run)."""
    if root.exists():
        for child in root.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                try:
                    child.unlink()
                except OSError:
                    pass
    root.mkdir(parents=True, exist_ok=True)


def clear_downloads(deployment: DeploymentConfig | None) -> None:
    """Empty the cross-project Tier-1 download cache (``cache.dir`` — OSM
    extracts, population rasters, GTFS, geocoding). Fail-open by design: the
    next apply re-downloads. This is the bust for a stale/partial cached
    population clip. No-op without a deployment."""
    if deployment is None:
        return
    _clear_dir_contents(Path(deployment.cache.dir))


def clear_scratch(deployment: DeploymentConfig | None) -> None:
    """Empty ``<data_dir>/scratch`` (orphaned per-run staging dirs + worker
    logs). No canonical data lives here. No-op without a deployment."""
    if deployment is None:
        return
    _clear_dir_contents(Path(deployment.storage.data_dir) / "scratch")


def factory_reset(backend: Any, deployment: DeploymentConfig | None) -> None:
    """Return the system to first-run state: delete every project (DB tiers +
    per-project dirs, via ``backend.delete_all_projects``) THEN clear the
    cross-project download cache + scratch. ``delete_all_projects`` raises
    ``ProjectInUseError`` (→ 409) if any run is in flight, so the fs clears only
    run once the DB wipe is known safe. Idempotent — safe to re-run."""
    backend.delete_all_projects()
    clear_downloads(deployment)
    clear_scratch(deployment)
