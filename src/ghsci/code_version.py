"""Deterministic ``code_version`` capture for snapshot, run and incident rows.

Format: ``<git-sha-short>[-dirty]/<package-version>``.

Two sources, in order:

1. ``GHSCI_CODE_VERSION`` from the environment. An immutable release has no
   ``.git``, so ``git rev-parse`` there returns ``unknown`` and every run and
   incident row would lose the deployed revision — exactly the thing an incident
   exists to identify. The release build writes this variable into a
   release-local ``release.env`` that both systemd units load.
2. ``git rev-parse --short HEAD`` in a checkout (development).

Falls back to ``unknown`` when neither is available. The release build treats
``unknown`` as a failed candidate: a release that cannot name itself does not
ship.
"""

from __future__ import annotations

import functools
import os
import subprocess
from importlib import metadata

CODE_VERSION_ENV = "GHSCI_CODE_VERSION"
UNKNOWN = "unknown"


def _git_short_sha() -> str:
    try:
        sha = subprocess.run(
            # A checkout's own git, from PATH; a release reads the env var.
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
            timeout=2,
        ).stdout.strip()
    except (subprocess.SubprocessError, FileNotFoundError):
        return UNKNOWN
    if not sha:
        return UNKNOWN
    try:
        dirty = subprocess.run(
            ["git", "status", "--porcelain"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=2,
        ).stdout.strip()
    except (subprocess.SubprocessError, FileNotFoundError):
        # The sha is the identity; the dirty marker is a convenience. A
        # ``git status`` that times out on a large working tree must not raise
        # out of ``code_version()`` — it is read at startup, by /health, and by
        # every run and incident write.
        return sha
    return f"{sha}-dirty" if dirty else sha


def _package_version() -> str:
    try:
        return metadata.version("ghsci")
    except metadata.PackageNotFoundError:
        return "0.0.0"


@functools.lru_cache(maxsize=1)
def code_version() -> str:
    """The deployed revision. Cached — this is process-constant by design, and
    every run/incident row written by this process must agree with what
    ``/api/v1/health`` reports."""
    override = os.environ.get(CODE_VERSION_ENV, "").strip()
    if override:
        return override
    return f"{_git_short_sha()}/{_package_version()}"
