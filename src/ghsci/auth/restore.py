"""``python -m ghsci.auth.restore`` — the *only* supported identity restore.

A separate entry point from ``ghsci.auth.backup`` on purpose: restore is the
dangerous half, it takes the exclusive lifecycle lock, and it must be
impossible to reach by mistyping a backup invocation.

Copying the files back by hand is explicitly unsupported (docs/DEPLOY.md). It
skips the session-generation bump — leaving live cookies from before the backup
working, including ones belonging to users disabled since — and skips
re-mirroring the activation marker, which leaves an activated deployment
refusing to start.

The implementation lives in ``ghsci.auth.backup`` beside the writer it must
stay consistent with; this module is the command surface.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ghsci.auth.backup import (
    BACKUP_MEMBERS,
    _generations_of,
    default_archive_dir,
    restore,
)
from ghsci.auth.env import add_env_file_argument, load_cli_context


def _generations(directory: Path) -> list[str]:
    """Stamps for which EVERY member exists — a pair that can be restored."""

    per_member = [
        {
            path.name.removeprefix(f"{name}.")
            for path in _generations_of(directory, name)
        }
        for name in BACKUP_MEMBERS
    ]
    if not per_member:
        return []
    complete = set.intersection(*per_member) if per_member else set()
    return sorted(complete, reverse=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ghsci.auth.restore",
        description="Restore an identity backup (API and workers must be stopped).",
    )
    parser.add_argument("--directory", type=Path, default=None)
    parser.add_argument(
        "--stamp", help="generation to restore; default the newest complete one"
    )
    parser.add_argument(
        "--list", action="store_true", help="list restorable generations and exit"
    )
    add_env_file_argument(parser)
    args = parser.parse_args(argv)
    deployment = load_cli_context(args.env_file).deployment

    directory: Path = args.directory or default_archive_dir()
    available = _generations(directory)
    if args.list:
        for candidate in available:
            print(candidate)
        return 0
    stamp: str | None = args.stamp or (available[0] if available else None)
    if stamp is None:
        print(f"no complete backup generation in {directory}")
        return 1

    for note in restore(deployment, directory=directory, stamp=stamp):
        print(note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
