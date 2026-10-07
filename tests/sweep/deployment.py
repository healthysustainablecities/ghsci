"""The sweep's deployment: one persistent data dir, one SHARED cache.

This is the single biggest cost decision in the sweep, so it gets its own
module rather than being buried in the driver.

``tests/e2e/conftest.py::workflow_client`` puts ``data_dir``, ``cache.dir`` and
``lineage.file_path`` under a function-scoped ``tmp_path``. That is right for a
test with a stubbed loader chain and catastrophic here: Tier-1 source caching is
cross-project and covers the OSM download and parse, the network graph and the
GTFS stats. With a per-case cache, ten config variants of one city re-download
and re-parse the same PBF ten times and re-query Overpass ten times. One shared
cache turns that into once. It is roughly the difference between a three-hour
sweep and a twenty-hour one, and it is also what keeps the sweep polite to
Geofabrik and Overpass.

The data dir is persistent for a second reason: combined with a deterministic
``uuid5`` project id, re-running a completed case returns ``nothing_to_do`` in
about a second. That is the resume mechanism — no checkpoint file to corrupt.
"""

from __future__ import annotations

import os
from pathlib import Path

from ghsci.settings.deployment import DeploymentConfig


def sweep_deployment(root: Path | None = None) -> DeploymentConfig:
    """A deployment rooted at a persistent directory.

    ``seed_builtin_examples`` is retired and seeding is ungated, so the app the
    driver builds seeds and reconciles the built-in example fixture at startup,
    which can wipe that fixture's data on drift. It never reaches a case: cases
    run under their own codenames (``case_codename``), never ``las-palmas``.
    """
    # Relative by default, so the sweep must be run from the repository root —
    # from anywhere else this silently starts a second, empty data directory and
    # the shared cache buys nothing.
    base = (root or Path(os.environ.get("GHSCI_SWEEP_DIR") or ".sweep")).expanduser()
    base = base.resolve()
    (base / "cache").mkdir(parents=True, exist_ok=True)
    (base / "uploads").mkdir(parents=True, exist_ok=True)
    (base / "lineage").mkdir(parents=True, exist_ok=True)
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(base),
                "uploads_dir": str(base / "uploads"),
            },
            "cache": {"dir": str(base / "cache")},
            "lineage": {"transport": "file", "file_path": str(base / "lineage")},
        }
    )
