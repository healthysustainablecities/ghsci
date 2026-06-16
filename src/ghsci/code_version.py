"""Deterministic ``code_version`` capture for snapshot rows.

Format: ``<git-sha-short>[-dirty]/<package-version>``. Computed once at
process start and reused for every snapshot row written by this process.
Falls back to ``unknown`` outside a git checkout.
"""

from __future__ import annotations

import functools
import subprocess
from importlib import metadata


def _git_short_sha() -> str:
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=2,
        ).stdout.strip()
    except (subprocess.SubprocessError, FileNotFoundError):
        return "unknown"
    if not sha:
        return "unknown"
    dirty = subprocess.run(
        ["git", "status", "--porcelain"],
        capture_output=True,
        text=True,
        timeout=2,
    ).stdout.strip()
    return f"{sha}-dirty" if dirty else sha


def _package_version() -> str:
    try:
        return metadata.version("ghsci")
    except metadata.PackageNotFoundError:
        return "0.0.0"


@functools.lru_cache(maxsize=1)
def code_version() -> str:
    return f"{_git_short_sha()}/{_package_version()}"
