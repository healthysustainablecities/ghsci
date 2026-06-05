"""Builtin loaders shipped with GHSCI.

Each module declares one or more loaders via ``@source_loader`` and
gets registered in the global ``LoaderRegistry`` at import time.

Importing this package registers the **source-selectable** loaders (the
ones a user picks in a ``SourceSelection`` — population/OSM/GTFS) plus the
foundational region/grid loaders. These modules only import light geo deps
(shapely/pyproj) at module level, so ``catalog.loaders`` can derive the
valid source loaders from the registry without paying for the heavy
pipeline loaders. The pipeline loaders (network, sample_point, poi,
open_space, accessibility) pull heavier deps (pyrosm/osmnx/rustworkx) and
register lazily when the resolver imports them at apply time.
"""

# Side-effect import: registers each builtin in loader_registry.
from ghsci.loaders.builtins.grid import GridLoader, GridLoaderParams
from ghsci.loaders.builtins.gtfs import GtfsLoader, GtfsLoaderParams
from ghsci.loaders.builtins.osm import OsmLoader, OsmLoaderParams
from ghsci.loaders.builtins.raster_grid import (
    RasterGridLoader,
    RasterGridLoaderParams,
)
from ghsci.loaders.builtins.region import RegionLoader, RegionLoaderParams

__all__ = [
    "GridLoader",
    "GridLoaderParams",
    "GtfsLoader",
    "GtfsLoaderParams",
    "OsmLoader",
    "OsmLoaderParams",
    "RasterGridLoader",
    "RasterGridLoaderParams",
    "RegionLoader",
    "RegionLoaderParams",
]
