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
imports, a module found by name — :func:`warn_on_thread_imports` reports from the
running worker, and :data:`FOUND_RUNNING` lists.
"""

from __future__ import annotations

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
        "osmfinder",
        "osmfinder.exceptions",
        "osmnx",
        "pandas",
        "pandas.errors",
        "pyarrow",
        "pyarrow.compute",
        "pyarrow.parquet",
        "pycountry",
        "pydantic",
        "pyogrio.errors",
        "pyproj",
        "pyrosm.graph_simplify",
        "quackosm",
        "rasterio",
        "rasterio.enums",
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
        "pandas.errors",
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


# What the worker's detector reported on the Las Palmas parity runs (OSM,
# population, GTFS; legacy_v4_16, legacy_v0, v1) once PRELOAD was in place:
# imports no scan of this code finds. Add what it reports next.
FOUND_RUNNING: dict[Phase, tuple[str, ...]] = {
    "data_preparation": (
        # First-party, imported inside a function by the legacy fold on arrays
        # (spatial/columnar_fold.py:simplify), on the network loader's thread;
        # numba and llvmlite come with it.
        "ghsci.spatial._fold_kernels",
    ),
    "indicators": (
        # First-party, imported inside functions by the reach and leg-capped
        # searches and the tile and snapshot builders; numba and llvmlite come
        # with the first two.
        "ghsci.indicators.builtins._reach_kernel",
        "ghsci.indicators.builtins._leg_cap_kernel",
        "ghsci.indicators.reporting_scope",
        # _code_identity.storage_code_files: find_spec imports the parent package.
        "ghsci_server",
        # numba, at its first compilation: cffi, which loads its backend and
        # parser as it is used.
        "_cffi_backend",
        "cffi",
        "pycparser",
        "colorama",
        "coverage",
        # geopandas and pandas, converting to and from Arrow.
        "geopandas.io._geoarrow",
        "pandas.core.arrays.arrow.extension_types",
        "pyarrow.pandas_compat",
        # An optional import tried while reading Arrow; absent here.
        "substrait",
    ),
}

# Modules preload tried and found not installed. A thread's later attempt holds
# no lock past the search, so the detector does not report it.
_absent: set[str] = set()


def preload(phase: Phase) -> None:
    """Import ``phase``'s modules on the calling thread. A module that isn't
    installed (an optional dependency) is skipped: the code that needs it raises
    where it uses it, as before."""
    for name in (*PRELOAD[phase], *FOUND_RUNNING[phase]):
        try:
            importlib.import_module(name)
        except ModuleNotFoundError:
            _absent.add(name)


def warn_on_thread_imports() -> None:
    """Log a WARNING when a top-level package is first imported on a thread
    other than the main one: its ``__init__`` then runs on that thread, holding
    the package's lock, which is how the deadlocks come about. It names the next
    gap for :data:`FOUND_RUNNING` before it can deadlock.

    A submodule of a package already loaded is not reported: a library loading
    its own internals as it works can deadlock only through an import cycle, and
    this code's own deferred imports are held by the tests. Uses the ``import``
    audit event, which Python raises only when a module is actually loaded, never
    for one already in ``sys.modules``. The hook stays for the life of the process
    (audit hooks cannot be removed); the worker installs it once, before dispatch.
    """
    log = logging.getLogger(__name__)
    main = threading.main_thread()
    seen: set[str] = set()
    logging_now = threading.local()

    def hook(event: str, args: tuple[Any, ...]) -> None:
        if event != "import" or getattr(logging_now, "on", False) or args[0] in _absent:
            return
        thread = threading.current_thread()
        package = str(args[0]).partition(".")[0]
        if thread is main or package in seen or package in sys.modules:
            return
        seen.add(package)
        logging_now.on = True
        try:
            log.warning("module first imported on thread %s: %s", thread.name, args[0])
        finally:
            logging_now.on = False

    sys.addaudithook(hook)
