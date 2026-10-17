"""The third-party modules a phase's threads import, imported before they start.

Python takes one lock per module while it imports it, so two threads making
first imports that take two locks in opposite orders deadlock (CPython raises
``_DeadlockError`` in one of them). Package ``__init__`` files that import their
own submodules invert the order whenever one thread imports the package and
another a submodule — rasterio, gtfs_kit, quackosm, exactextract and rustworkx
are imported both ways inside functions here. The orchestrator therefore imports
everything below on its dispatch thread before it starts a pool: the download
pool runs beside the loader chain, publication beside the indicators, then the
indicator pool. A module already loaded costs nothing.

Each tuple holds exactly the third-party modules imported inside functions in
that phase's code (``tests/unit/test_imports_and_threads.py`` derives it from
the source and compares), so a new deferred import fails the tests until it is
listed here. What no scan of this code can see — a library's own deferred
imports — :func:`warn_on_thread_imports` reports from the running worker.
"""

from __future__ import annotations

import contextlib
import importlib
import logging
import sys
import threading
from typing import Any, Literal

Phase = Literal["data_preparation", "indicators"]

PRELOAD: dict[Phase, tuple[str, ...]] = {
    # ghsci/loaders, ghsci/spatial, ghsci/roi
    "data_preparation": (
        # First-party: a package whose __init__ imports its own submodules, which
        # the loaders import inside functions and the worker's startup does not
        # load under every storage edition.
        "ghsci.storage.duckdb",
        "exactextract",
        "exactextract.exact_extract",
        "exactextract.raster",
        "geopandas",
        "gtfs_kit",
        "gtfs_kit.helpers",
        "httpx",
        "numpy",
        "osmnx",
        "pandas",
        "pyarrow",
        "pyarrow.compute",
        "pyarrow.parquet",
        "pycountry",
        "pydantic",
        "pyproj",
        "pyrosm.graph_simplify",
        "quackosm",
        "quackosm.osm_extracts",
        "quackosm.osm_extracts.extract",
        "rasterio",
        "rasterio.errors",
        "rasterio.io",
        "rasterio.merge",
        "rasterio.transform",
        "rasterio.warp",
        "rasterio.windows",
        "rio_cogeo.cogeo",
        "scipy.spatial",
        "shapely",
        "shapely.geometry",
        "shapely.ops",
        "shapely.prepared",
        "shapely.strtree",
        "shapely.wkb",
    ),
    # ghsci/indicators, ghsci/spatial, ghsci/roi
    "indicators": (
        "geopandas",
        "numpy",
        "osmnx",
        "pandas",
        "pyarrow",
        "pyarrow.parquet",
        "pydantic",
        "pyproj",
        "pyrosm.graph_simplify",
        "rustworkx",
        "rustworkx.visit",
        "scipy.sparse",
        "scipy.sparse.csgraph",
        "scipy.spatial",
        "shapely",
        "shapely.geometry",
        "shapely.strtree",
    ),
}


def preload(phase: Phase) -> None:
    """Import ``phase``'s modules on the calling thread. A module that isn't
    installed (an optional dependency) is skipped: the code that needs it raises
    where it uses it, as before."""
    for name in PRELOAD[phase]:
        with contextlib.suppress(ModuleNotFoundError):
            importlib.import_module(name)


def warn_on_thread_imports() -> None:
    """Log a WARNING the first time a package is imported on a thread other than
    the main one: the next gap in :data:`PRELOAD`, named before it can deadlock.

    Uses the ``import`` audit event, which Python raises only when a module is
    actually loaded, never for one already in ``sys.modules``. The hook stays for
    the life of the process (audit hooks cannot be removed); the worker installs
    it once, before dispatch.
    """
    log = logging.getLogger(__name__)
    main = threading.main_thread()
    seen: set[str] = set()
    logging_now = threading.local()

    def hook(event: str, args: tuple[Any, ...]) -> None:
        if event != "import" or getattr(logging_now, "on", False):
            return
        thread = threading.current_thread()
        package = str(args[0]).partition(".")[0]
        if thread is main or package in seen:
            return
        seen.add(package)
        logging_now.on = True
        try:
            log.warning("module first imported on thread %s: %s", thread.name, args[0])
        finally:
            logging_now.on = False

    sys.addaudithook(hook)
