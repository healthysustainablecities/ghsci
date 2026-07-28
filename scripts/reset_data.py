"""Offline PHYSICAL reset — delete all GHSCI-owned persistent files.

The irreversible, byte-level counterpart to the online factory reset
(``POST /api/v1/system/reset``): with the API + workers STOPPED, physically remove
the global DuckDB file (and verified companions), project DBs, artifacts, downloads,
scratch, staging, uploads, and the file-lineage root — then cold start recreates a
genuinely new schema.

Safety:
- requires ``--yes``;
- loads ``DeploymentConfig`` from the environment WITHOUT constructing a
  ``StorageManager``/``DuckdbBackend`` (those would create/migrate the DB being
  deleted);
- acquires the **exclusive** advisory lifecycle lock — if a cooperating API/worker
  is running (holding the shared lock) this fails and nothing is touched;
- as defense-in-depth, storage-layer probes the global DB + every project DB
  under the validated ``project_db_dir`` and aborts on a lock conflict (catches
  non-cooperating / orphan processes the advisory lock can't see);
- validates every target against the configuration-derived allowlist (protected
  anchors, symlinks, overlap) before deleting anything;
- prints the plan (paths + sizes) first;
- exits non-zero if any target fails or remains.

Usage::

    python -m scripts.reset_data --yes
    make reset-data RESET_ARGS="--yes"

The legacy CWD-relative osmnx cache (``./cache``) is removed ONLY with
``--include-legacy-cwd-osmnx-cache`` (printed + validated first). The lifecycle lock
file itself is coordination metadata and is deliberately never deleted.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ghsci.api import maintenance_service as svc
from ghsci.api.errors import MaintenanceSafetyError
from ghsci.api.maintenance_service import ResetTarget
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.duckdb.connection import database_has_lock_conflict
from ghsci.storage.lifecycle_lock import LifecycleLock, LifecycleLockError


def _human(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def _probe_db_locks(storage: object) -> list[str]:
    """Probe the global DB + project DBs through the storage-layer lock helper.

    Project files are enumerated from the known
    ``<project_db_dir>/<uuid>/project.duckdb`` layout, never a recursive glob.
    """
    candidates: list[Path] = [Path(storage.global_db_path)]  # type: ignore[attr-defined]
    project_root = Path(storage.project_db_dir)  # type: ignore[attr-defined]
    if project_root.is_dir():
        for child in sorted(project_root.iterdir()):
            db = child / "project.duckdb"
            if db.is_file():
                candidates.append(db)
    locked: list[str] = []
    for db in candidates:
        if database_has_lock_conflict(db):
            locked.append(str(db))
    return locked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="reset_data", description="Offline physical reset of GHSCI storage."
    )
    parser.add_argument(
        "--yes", action="store_true", help="Actually delete (required to proceed)."
    )
    parser.add_argument(
        "--include-legacy-cwd-osmnx-cache",
        action="store_true",
        help="Also remove the legacy CWD-relative osmnx cache (./cache).",
    )
    args = parser.parse_args(argv)

    deployment = DeploymentConfig()
    storage = deployment.storage

    manifest = svc.build_reset_manifest(deployment, operation="offline_reset")
    if args.include_legacy_cwd_osmnx_cache:
        manifest.append(
            ResetTarget(
                key="legacy_cwd_osmnx_cache",
                path=Path.cwd() / "cache",
                target_kind="directory",
                online_action="none",
                offline_action="remove",
                cleanup_actions=frozenset({"offline_reset"}),
            )
        )

    try:
        resolved = svc.validate_reset_manifest(manifest, deployment)
    except MaintenanceSafetyError as exc:
        print(
            f"Refusing: unsafe reset target categories: {exc.categories}",
            file=sys.stderr,
        )
        return 2

    removable = [(t, p) for t, p in resolved if t.offline_action == "remove"]
    print("Offline physical reset — the following will be REMOVED:")
    for target, path in removable:
        print(f"  [{target.key}] {path}  ({_human(svc._dir_size(path))})")

    if not args.yes:
        print(
            "\nDry run. Re-run with --yes to proceed. The API and ALL workers must "
            "be stopped first.",
            file=sys.stderr,
        )
        return 1

    lock = LifecycleLock.for_global_db(storage.global_db_path)
    try:
        lock.acquire_exclusive()
    except LifecycleLockError as exc:
        print(f"Refusing: {exc}", file=sys.stderr)
        return 3

    try:
        conflicts = _probe_db_locks(storage)
        if conflicts:
            print(
                "Refusing: DuckDB files are locked by another process "
                f"(stop the API/workers): {conflicts}",
                file=sys.stderr,
            )
            return 3
        failures = svc.remove_offline_targets(resolved)
    finally:
        lock.release()

    if failures:
        print(
            f"Reset INCOMPLETE — leftovers remain for categories: {failures}",
            file=sys.stderr,
        )
        return 4
    print(
        "Offline reset complete. Storage is physically empty; a cold start recreates "
        "the schema and runs configured example reconciliation."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
