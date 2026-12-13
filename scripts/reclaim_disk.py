"""Offline disk reclaim — result-history retention + database compaction.

The measured facts this exists for (2026-09, a 20 GB dev data dir): 53–67 % of
``curated.indicator_result`` rows belonged to superseded result sets nothing
reads, and up to 90 % of the remainder were sample-grain compute intermediates
the rowless-by-design change (#341) stopped writing but never removed. DuckDB
frees deleted blocks for reuse yet never shrinks the file, so the prune is
paired with a copy-and-swap compaction.

Since the post-publish retention hook, every successful run prunes its own
superseded history, so this script's prune step mostly matters for pre-hook
debt; the compaction — returning freed pages to the filesystem — remains
something only an offline pass (or the admin reclaim endpoint) can do.

What it does, per project database:

1. ``prune_result_history`` — keep only what serving and provenance read:
   published-generation members, the newest succeeded set per (slug, scenario,
   network mode), and running sets; purge historical sample-grain rows and
   stamp their surviving sets rowless-by-design.
2. optionally ``compact_project_storage`` — rewrite the file, return the freed
   bytes to the filesystem.

Safety — the same posture as ``scripts/reset_data.py``:

- requires the API + workers to be STOPPED: probes the **exclusive** lifecycle
  lock (released before the backend takes it shared, as in
  ``ghsci.auth.activate``), and every per-project step additionally runs under
  the project's file-exclusivity claim;
- ``--yes`` is required to mutate; without it the run is a DRY RUN printing
  the exact counts and byte totals it would reclaim;
- deletes only via the typed repository/backend operations — no path
  arithmetic, no ``rm``.

Usage::

    uv run python -m scripts.reclaim_disk               # dry run, all projects
    uv run python -m scripts.reclaim_disk --yes         # prune + compact
    uv run python -m scripts.reclaim_disk --yes --no-compact
    uv run python -m scripts.reclaim_disk --yes --project <uuid>
"""

from __future__ import annotations

import argparse
import sys

from ghsci.indicators._ephemeral import ephemeral_slugs_to_grain
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import ProjectInUseError
from ghsci.storage.lifecycle_lock import LifecycleLock, LifecycleLockError
from ghsci.storage.manager import StorageManager


def _human(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--yes", action="store_true", help="actually delete (default: dry run)"
    )
    parser.add_argument(
        "--project",
        action="append",
        default=None,
        help="project id (repeatable; default: every project)",
    )
    parser.add_argument(
        "--no-compact",
        action="store_true",
        help="skip the copy-and-swap file compaction after a real prune",
    )
    parser.add_argument(
        "--keep-ephemeral-rows",
        action="store_true",
        help="do not purge historical sample-grain intermediate rows",
    )
    args = parser.parse_args(argv)
    dry_run = not args.yes

    deployment = DeploymentConfig()
    lock = LifecycleLock.for_global_db(deployment.storage.global_db_path)
    try:
        lock.acquire_exclusive()
    except LifecycleLockError as exc:
        print(f"refusing: {exc} — stop the API/workers first", file=sys.stderr)
        return 2
    # Probe only: DuckdbBackend takes this lock SHARED on construction, and an
    # flock conflicts per open file description, so holding it would refuse our
    # own backend.
    lock.release()

    manager = StorageManager(deployment=deployment)
    backend = manager.open_global_backend()
    try:
        records = manager.open_control_plane().project_config.list_projects()
        wanted = set(args.project or [])
        if wanted:
            records = [r for r in records if str(r.id) in wanted]
            missing = wanted - {str(r.id) for r in records}
            if missing:
                print(f"unknown project id(s): {sorted(missing)}", file=sys.stderr)
                return 2
        ephemeral = {} if args.keep_ephemeral_rows else ephemeral_slugs_to_grain()

        mode = "DRY RUN (pass --yes to apply)" if dry_run else "APPLYING"
        print(
            f"{mode} — {len(records)} project(s), "
            f"{len(ephemeral)} compute-intermediate slug(s)"
        )

        total_rows = 0
        total_bytes_freed = 0
        failures = 0
        for record in records:
            pid = ProjectId(record.id)
            label = f"{record.codename} ({record.id})"
            try:
                project = backend.open_project_backend(pid)
                report = project.indicator_result.prune_result_history(
                    ephemeral_slugs_to_grain=ephemeral, dry_run=dry_run
                )
                backend.close_project_backend(pid)
            except ProjectInUseError as exc:
                print(f"  SKIP {label}: busy — {exc}")
                failures += 1
                continue
            rows = report.superseded_rows_deleted + report.ephemeral_rows_deleted
            total_rows += rows
            print(
                f"  {label}: -{report.superseded_sets_deleted} superseded sets "
                f"({report.superseded_rows_deleted:,} rows), "
                f"-{report.ephemeral_rows_deleted:,} intermediate rows "
                f"({report.ephemeral_sets_stamped} sets stamped), "
                f"-{report.orphan_generations_deleted} orphan generations"
            )
            if not dry_run and not args.no_compact and rows:
                try:
                    before, after = backend.compact_project_storage(pid)
                except ProjectInUseError as exc:
                    print(f"    compact SKIPPED: busy — {exc}")
                    failures += 1
                    continue
                if before:
                    total_bytes_freed += max(before - after, 0)
                    print(
                        f"    compacted: {_human(before)} → {_human(after)} "
                        f"(freed {_human(max(before - after, 0))})"
                    )

        verb = "would remove" if dry_run else "removed"
        print(
            f"TOTAL: {verb} {total_rows:,} result rows"
            + ("" if dry_run else f"; freed {_human(total_bytes_freed)} on disk")
        )
        return 1 if failures else 0
    finally:
        manager.close_control_plane()
        close = getattr(backend, "close", None)
        if callable(close):
            close()


if __name__ == "__main__":
    raise SystemExit(main())
