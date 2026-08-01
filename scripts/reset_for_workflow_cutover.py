#!/usr/bin/env python
"""Clean-start cutover to the server-owned workflow (ADR 0003 §5.1).

One command instead of manual deletion, because the manual version is a
sequence of ``mv`` and ``rm`` runs against paths that look alike, performed once
under time pressure on a machine holding the only copy.

What it does, in order::

    refuse if the API or any worker is running
    validate the archive destination
    move the old data directories into a timestamped archive
    initialise the SQLite control plane
    verify it
    print a machine-readable report

Archive, never delete. The clean start is authorised (ADR D3) but "authorised to
discard" and "deleted in a way nobody can undo" are different things, and the
difference costs one ``mv``.

``data/cache`` is kept by default. Its entries are content-addressed by *source
identity* — the OSM extract by ``extract_id``+md5, the population raster by its
product — not by project id, so they survive a clean start intact and re-earning
them means re-downloading roughly a gigabyte. ``data/artifacts`` is the opposite:
keyed per project by input fingerprint, so it goes.

Run with ``--yes`` to act; without it, this is a dry run that prints the plan.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghsci.settings import DeploymentConfig
from ghsci.storage.lifecycle_lock import LifecycleLock, LifecycleLockError
from ghsci.storage.sqlite.backend import SqliteControlPlane, default_control_db_path

# Everything the workflow model supersedes or re-derives. `cache` and `uploads`
# are deliberately absent — see the module docstring.
_ARCHIVED_DIRS = ("projects", "artifacts", "scratch", "staging")
_ARCHIVED_FILES = ("global.duckdb",)

EXIT_OK = 0
EXIT_DRY_RUN = 1
EXIT_REFUSED = 3


def _archive_root(data_dir: Path, stamp: str) -> Path:
    return data_dir / "archive" / f"pre-workflow-{stamp}"


def _validate_destination(destination: Path, data_dir: Path) -> str | None:
    """Reject a destination that would be moved into itself.

    ``--archive-to data/projects/backup`` is the failure this exists for: the
    move destroys its own target halfway through and the error arrives after
    the data is gone.
    """

    destination = destination.resolve()
    for name in _ARCHIVED_DIRS:
        source = (data_dir / name).resolve()
        if destination == source or source in destination.parents:
            return (
                f"archive destination {destination} is inside {source}, which this "
                "command moves"
            )
    return None


def _plan(data_dir: Path) -> list[Path]:
    """What exists and would move. Absent paths are simply not in the plan."""

    candidates = [data_dir / name for name in (*_ARCHIVED_DIRS, *_ARCHIVED_FILES)]
    return [path for path in candidates if path.exists()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument(
        "--archive-to",
        type=Path,
        default=None,
        help="Archive destination. Defaults to data/archive/pre-workflow-<timestamp>.",
    )
    parser.add_argument(
        "--discard-cache",
        action="store_true",
        help=(
            "Also archive data/cache. Off by default: its entries are content-"
            "addressed by source identity, so they survive a clean start and "
            "re-earning them costs about a gigabyte of downloads."
        ),
    )
    parser.add_argument("--yes", action="store_true", help="Actually do it.")
    args = parser.parse_args(argv)

    deployment = DeploymentConfig()
    data_dir = (args.data_dir or Path(deployment.storage.data_dir)).resolve()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    destination = (args.archive_to or _archive_root(data_dir, stamp)).resolve()

    # Derived from the SAME resolved data_dir the archive step uses. Taking it
    # from the deployment instead let --data-dir archive one tree and
    # initialise the control plane beside a different one.
    control_db = data_dir / default_control_db_path(deployment).name

    moving = _plan(data_dir)
    if args.discard_cache and (data_dir / "cache").exists():
        moving.append(data_dir / "cache")

    report: dict[str, Any] = {
        "data_dir": str(data_dir),
        "archive_to": str(destination),
        "archived": [],
        "control_plane": str(control_db),
        "kept_cache": not args.discard_cache,
        "applied": False,
    }

    if problem := _validate_destination(destination, data_dir):
        print(f"Refusing: {problem}", file=sys.stderr)
        return EXIT_REFUSED

    if not args.yes:
        report["would_archive"] = [str(p) for p in moving]
        print(json.dumps(report, indent=2))
        print(
            "\nDry run. Re-run with --yes to proceed. The API and ALL workers must "
            "be stopped first.",
            file=sys.stderr,
        )
        return EXIT_DRY_RUN

    # The same lock the API and every worker hold shared for their lifetime, so
    # taking it exclusively is proof that nothing is running — not a guess based
    # on a pid file that outlives its process.
    lock = LifecycleLock.for_global_db(Path(deployment.storage.global_db_path))
    try:
        lock.acquire_exclusive()
    except LifecycleLockError as exc:
        print(f"Refusing: {exc}", file=sys.stderr)
        return EXIT_REFUSED

    try:
        destination.mkdir(parents=True, exist_ok=True)
        for path in moving:
            target = destination / path.name
            if target.exists():
                # A previous partial run already moved this one. Skipping keeps
                # the command re-runnable after an interruption, which is when
                # it is most likely to be run again.
                continue
            shutil.move(str(path), str(target))
            report["archived"].append(str(path))

        plane = SqliteControlPlane(control_db)
        try:
            problems = plane.integrity_check()
        finally:
            plane.close()
        report["integrity_problems"] = problems
        report["applied"] = True

        for name in ("projects", "artifacts", "scratch", "staging", "uploads"):
            (data_dir / name).mkdir(parents=True, exist_ok=True)

        print(json.dumps(report, indent=2))
        if problems:
            print(
                f"Control plane initialised WITH problems: {problems}", file=sys.stderr
            )
            return EXIT_REFUSED
        return EXIT_OK
    finally:
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
