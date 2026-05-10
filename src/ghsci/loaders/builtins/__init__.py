"""Builtin loaders shipped with GHSCI.

Each module declares one or more loaders via ``@source_loader`` and
gets registered in the global ``LoaderRegistry`` at import time.
Importing this package eagerly imports every builtin so they are
available to the loader DAG runner.
"""

# Side-effect import: registers each builtin in loader_registry.
from ghsci.loaders.builtins.grid import GridLoader, GridLoaderParams
from ghsci.loaders.builtins.population import GhsPopLoader, GhsPopLoaderParams
from ghsci.loaders.builtins.raster_grid import (
    RasterGridLoader,
    RasterGridLoaderParams,
)
from ghsci.loaders.builtins.region import RegionLoader, RegionLoaderParams

__all__ = [
    "GhsPopLoader",
    "GhsPopLoaderParams",
    "GridLoader",
    "GridLoaderParams",
    "RasterGridLoader",
    "RasterGridLoaderParams",
    "RegionLoader",
    "RegionLoaderParams",
]
