"""
Spatial Data Loaders Module

This module provides a comprehensive set of loaders for various spatial and non-spatial
data formats. All loaders follow a consistent interface and support optional spatial
filtering and transformation.

Supported Formats:
- Spatial: GeoJSON, Shapefile, GeoPackage, GeoParquet, PBF, Raster
- Non-spatial: CSV, Excel, Parquet, JSON, Pickle, Joblib
- Network: OSMnx graphs and features

Key Features:
- Spatial filtering with bounds
- CRS transformation
- Caching for OSMnx operations
- Compression support for pickle files
- Comprehensive error handling

Usage:
    from ghsci.spatial.datasources.loaders import load_geojson, load_raster

    # Load with spatial filtering
    gdf = load_geojson('data.geojson', bounds=(minx, miny, maxx, maxy), crs='EPSG:4326')

    # Load raster with band selection
    da = load_raster('dem.tif', bands=[1], bounds=(minx, miny, maxx, maxy))
"""

# Standard library imports
import bz2
import functools
import gzip
import hashlib
import json
import logging
import lzma
import os
import pickle
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol, Tuple, Union

import geopandas as gpd
import pandas as pd

# Third-party imports (lightweight)
from fiona.errors import FionaError

# Optional imports (lightweight)
try:
    import joblib
except ImportError:
    joblib = None

# NOTE: Avoid importing utils.geometry at module import time to prevent circular imports.


# Lazy import functions for heavy dependencies
def _get_rioxarray():
    """Lazy import of rioxarray."""
    try:
        import rioxarray

        return rioxarray
    except ImportError:
        raise ImportError(
            "rioxarray is required for raster loading. Install with: pip install rioxarray"
        )


def _get_xarray():
    """Lazy import of xarray."""
    try:
        import xarray as xr

        return xr
    except ImportError:
        raise ImportError(
            "xarray is required for raster loading. Install with: pip install xarray"
        )


def _get_quackosm():
    """Lazy import of quackosm."""
    try:
        import quackosm as qosm

        return qosm
    except ImportError:
        raise ImportError(
            "QuackOSM is required for PBF loading. Install with: pip install quackosm"
        )


def _get_osmnx():
    """Lazy import of osmnx."""
    try:
        import osmnx as ox

        # Stable cache directory (do not depend on process CWD).
        from ghsci.settings.core_config import CoreConfig

        cache_dir = CoreConfig().cache.disk.dir / "osmnx"
        cache_dir.mkdir(parents=True, exist_ok=True)

        ox.settings.use_cache = True
        ox.settings.log_console = False
        ox.settings.cache_folder = str(cache_dir)
        ox.settings.data_folder = str(cache_dir)
        ox.settings.downloads_folder = str(cache_dir)
        ox.settings.imgs_folder = str(cache_dir)
        ox.settings.logs_folder = str(cache_dir)

        return ox
    except ImportError:
        raise ImportError(
            "OSMnx is required for network loading. Install with: pip install osmnx"
        )


# Loader protocol definition
class LoaderProtocol(Protocol):
    """Protocol for loader functions.

    Spatial loaders support bounds and crs parameters for spatial filtering and transformation.
    Non-spatial loaders ignore these parameters gracefully.
    """

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        ...


# Constants
CACHE_ENABLED = True
CACHE_EXPIRY_DAYS = 30
CACHE_COMPRESSION = False

# File format mappings
SPATIAL_FORMATS = {"geojson", "shapefile", "geopackage", "geoparquet", "pbf", "raster"}
NON_SPATIAL_FORMATS = {"csv", "excel", "parquet", "json", "pickle", "joblib"}
NETWORK_FORMATS = {"osmnx_graph", "osmnx_features"}


# Configure module logger
logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


# Cache functionality moved to ghsci.cache module


# Enhanced Loader Registry
class LoaderRegistry:
    """Registry for loader functions with metadata."""

    def __init__(self):
        self._loaders: Dict[str, LoaderProtocol] = {}
        self._metadata: Dict[str, Dict[str, Any]] = {}

    def register(
        self,
        name: str,
        loader: LoaderProtocol,
        spatial: bool = False,
        file_extensions: Optional[List[str]] = None,
        supports_bounds: Optional[bool] = None,
        supports_crs: Optional[bool] = None,
    ) -> None:
        """Register a loader function with metadata."""
        self._loaders[name] = loader
        self._metadata[name] = {
            "spatial": spatial,
            "file_extensions": file_extensions or [],
            "supports_bounds": (
                supports_bounds if supports_bounds is not None else spatial
            ),
            "supports_crs": supports_crs if supports_crs is not None else spatial,
        }

    def get(self, name: str) -> Optional[LoaderProtocol]:
        """Get a loader function by name."""
        return self._loaders.get(name)

    def get_metadata(self, name: str) -> Optional[Dict[str, Any]]:
        """Get metadata for a loader."""
        return self._metadata.get(name)

    def list_spatial(self) -> List[str]:
        """List all spatial loaders."""
        return [name for name, meta in self._metadata.items() if meta["spatial"]]

    def list_non_spatial(self) -> List[str]:
        """List all non-spatial loaders."""
        return [name for name, meta in self._metadata.items() if not meta["spatial"]]

    def supports_format(self, name: str, extension: str) -> bool:
        """Check if a loader supports a file extension."""
        return extension in self._metadata.get(name, {}).get("file_extensions", [])

    def get_all(self) -> Dict[str, LoaderProtocol]:
        """Get all registered loaders."""
        return self._loaders.copy()

    def get_all_metadata(self) -> Dict[str, Dict[str, Any]]:
        """Get all loader metadata."""
        return self._metadata.copy()


# Global instances
loader_registry = LoaderRegistry()


# Utility Functions
def _resolve_data_path(path: str) -> Path:
    """Resolve path relative to config data directory, or use absolute path as-is."""
    path_obj = Path(path)

    if path_obj.is_absolute():
        return path_obj

    # Import here to avoid circular imports
    try:
        from ghsci.settings.core_config import CoreConfig

        # IMPORTANT: avoid get_settings() (loads config.yaml). Loader should be usable in job execution.
        return CoreConfig().data_dir / path_obj
    except Exception as e:
        logger.error(f"Failed to resolve data path '{path}': {e}")
        raise


def resolve_data_path(func: Callable) -> Callable:
    """Decorator to resolve first argument (path) relative to data directory."""

    @functools.wraps(func)
    def wrapper(path: str, *args, **kwargs) -> Any:
        resolved_path = _resolve_data_path(path)
        return func(str(resolved_path), *args, **kwargs)

    return wrapper


def _generate_cache_key(
    place: Optional[str] = None,
    network_type: Optional[str] = None,
    tags: Optional[Dict] = None,
    bounds: Optional[Tuple] = None,
    **kwargs,
) -> str:
    """Generate cache key from parameters."""
    # Create a dictionary of all parameters for hashing
    params = {
        "place": place,
        "network_type": network_type,
        "tags": tags,
        "bounds": bounds,
        **kwargs,
    }

    # Convert to JSON string for consistent hashing
    param_str = json.dumps(params, sort_keys=True, default=str)

    # Generate hash
    hash_obj = hashlib.md5(param_str.encode("utf-8"))
    return hash_obj.hexdigest()[:16]  # Use first 16 characters


def _apply_spatial_postprocessing(
    data: Any,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
) -> Any:
    """Apply bounds filtering and CRS transformation to spatial data."""
    if hasattr(data, "cx") and bounds:
        minx, miny, maxx, maxy = bounds
        data = data.cx[minx:maxx, miny:maxy]

    if hasattr(data, "to_crs") and crs:
        current_crs = getattr(data, "crs", None)
        if current_crs is not None and str(current_crs) != str(crs):
            data = data.to_crs(crs)

    return data


def _handle_loader_error(operation: str, path: str, error: Exception) -> None:
    """Standardized error handling for loaders."""
    logger.error(f"Failed to {operation} file {path}: {error}")
    if isinstance(error, (ValueError, ImportError)):
        raise  # Preserve specific errors
    else:
        raise RuntimeError(f"Failed to {operation} file {path}: {error}") from error


def _validate_spatial_params(
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
) -> None:
    """Validate spatial parameters."""
    if bounds is not None:
        if len(bounds) != 4:
            raise ValueError("Bounds must be a 4-tuple (minx, miny, maxx, maxy)")
        minx, miny, maxx, maxy = bounds
        if minx >= maxx or miny >= maxy:
            raise ValueError(
                "Invalid bounds: min coordinates must be less than max coordinates"
            )

    if crs is not None:
        if not isinstance(crs, (str, int)):
            raise ValueError("CRS must be a string or integer")


def _load_geopandas_format(
    path: str,
    reader: Any,
    *,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **reader_kwargs: Any,
) -> gpd.GeoDataFrame:
    """Load geospatial data using GeoPandas readers with post-processing."""
    try:
        gdf = reader(path, **reader_kwargs)
        if "geometry" in gdf.columns:
            gdf.set_geometry("geometry", inplace=True)

        return _apply_spatial_postprocessing(gdf, bounds, crs)
    except (FionaError, IOError) as e:
        _handle_loader_error("load", path, e)


@resolve_data_path
def load_geojson(
    path: str,
    *,
    layer: Optional[str] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **kwargs: Any,
) -> gpd.GeoDataFrame:
    """Load GeoJSON file."""
    _validate_spatial_params(bounds, crs)
    return _load_geopandas_format(
        path, gpd.read_file, layer=layer, bounds=bounds, crs=crs, **kwargs
    )


@resolve_data_path
def load_shapefile(
    path: str,
    *,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **kwargs: Any,
) -> gpd.GeoDataFrame:
    """Load Shapefile."""
    _validate_spatial_params(bounds, crs)
    return _load_geopandas_format(path, gpd.read_file, bounds=bounds, crs=crs, **kwargs)


@resolve_data_path
def load_geopackage(
    path: str,
    *,
    layer: Optional[str] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **kwargs: Any,
) -> gpd.GeoDataFrame:
    """Load GeoPackage file."""
    _validate_spatial_params(bounds, crs)
    return _load_geopandas_format(
        path, gpd.read_file, layer=layer, bounds=bounds, crs=crs, **kwargs
    )


@resolve_data_path
def load_geoparquet(
    path: str,
    *,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    engine: Optional[str] = None,
    **kwargs: Any,
) -> gpd.GeoDataFrame:
    """Load GeoParquet file."""
    _validate_spatial_params(bounds, crs)
    return _load_geopandas_format(
        path, gpd.read_parquet, bounds=bounds, crs=crs, engine=engine, **kwargs
    )


@resolve_data_path
def load_pbf(
    path: str,
    *,
    tags: Optional[Dict[str, Union[str, List[str]]]] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    quackosm_kwargs: Optional[Dict[str, Any]] = None,
) -> gpd.GeoDataFrame:
    """Load OSM data from PBF file using QuackOSM.

    Args:
        path: Path to PBF file (resolved relative to data directory)
        tags: Optional dict of OSM tags to filter. Keys are tag names (e.g., 'amenity'),
            values can be:
            - True: retrieve all objects with the tag
            - str: retrieve single tag-value pair (e.g., 'restaurant')
            - list[str]: retrieve all values in the list (e.g., ['bakery', 'bicycle'])
            Example: {'amenity': 'restaurant', 'leisure': True, 'shop': ['bakery', 'bicycle']}
        bounds: Optional bounding box (minx, miny, maxx, maxy) for spatial filtering.
            If provided, filtering happens during PBF parsing (efficient).
        crs: Optional target CRS for transformation (e.g., 'EPSG:4326').
            Applied after loading if bounds filtering was used, or during post-processing.
        quackosm_kwargs: Optional dict of additional PbfFileReader parameters.
            Can include: working_directory, compression, verbosity_mode, etc.
            See QuackOSM PbfFileReader documentation for full list.

    Returns:
        GeoDataFrame with OSM features. Empty GeoDataFrame if no features found.

    Raises:
        FileNotFoundError: If PBF file doesn't exist
        ValueError: If path is not a PBF file, or if bounds/CRS are invalid
        TypeError: If tags structure is invalid
        ImportError: If QuackOSM is not installed
        RuntimeError: If PBF loading fails or returns unexpected type

    Note:
        Returns empty GeoDataFrame if no features found.
        Bounds filtering (if provided) happens during PBF parsing for efficiency.

    Example:
        >>> # Load all restaurants
        >>> gdf = load_pbf("data.osm.pbf", tags={"amenity": "restaurant"})

        >>> # Load with spatial bounds
        >>> gdf = load_pbf("data.osm.pbf", bounds=(0, 0, 1, 1), crs="EPSG:3857")

        >>> # Load with custom QuackOSM parameters
        >>> gdf = load_pbf("data.osm.pbf", quackosm_kwargs={"verbosity_mode": "silent"})
    """
    qosm = _get_quackosm()
    _validate_spatial_params(bounds, crs)

    # Validate path exists and is a PBF file
    path_obj = Path(path)
    if not path_obj.exists():
        raise FileNotFoundError(f"PBF file not found: {path}")

    if not path.lower().endswith(".pbf"):
        raise ValueError(f"Expected PBF file, got: {path}")

    # Validate tags structure
    if tags is not None:
        if not isinstance(tags, dict):
            raise TypeError(f"tags must be a dict, got {type(tags)}")
        for key, value in tags.items():
            if not isinstance(key, str):
                raise TypeError(f"Tag keys must be strings, got {type(key)}")
            # QuackOSM accepts: True, string, or list of strings
            if not isinstance(value, (bool, str, list)):
                raise TypeError(
                    f"Tag values must be bool, str, or list, got {type(value)}"
                )
            if isinstance(value, list):
                if not all(isinstance(v, str) for v in value):
                    raise TypeError("Tag value lists must contain only strings")

    try:
        from shapely.geometry import box

        # Build PbfFileReader initialization parameters
        reader_kwargs = {}

        # Add tags_filter if provided
        if tags:
            reader_kwargs["tags_filter"] = tags

        # Convert bounds tuple to shapely box geometry for geometry_filter
        if bounds:
            minx, miny, maxx, maxy = bounds
            reader_kwargs["geometry_filter"] = box(minx, miny, maxx, maxy)

        # Merge with user-provided quackosm_kwargs (for other PbfFileReader params)
        if quackosm_kwargs:
            reader_kwargs.update(quackosm_kwargs)

        # Create PbfFileReader instance and convert
        reader = qosm.PbfFileReader(**reader_kwargs)
        gdf = reader.convert_pbf_to_geodataframe(path)

        # Validate result type
        if not isinstance(gdf, gpd.GeoDataFrame):
            raise RuntimeError(f"QuackOSM returned {type(gdf)}, expected GeoDataFrame")

        # Log success
        logger.info(f"Loaded {len(gdf)} features from {path}")

        # Warn if no features found
        if len(gdf) == 0:
            if tags:
                logger.warning(f"No features found for tags {tags} in {path}")
            else:
                logger.warning(f"No features found in {path}")

        # Apply CRS transformation if needed (bounds filtering already done by QuackOSM)
        # Note: bounds filtering was done during parsing, so we only need CRS transformation
        if crs:
            current_crs = getattr(gdf, "crs", None)
            if current_crs is not None and str(current_crs) != str(crs):
                gdf = gdf.to_crs(crs)

        return gdf
    except Exception as e:
        _handle_loader_error("load PBF", path, e)
        raise  # Explicit re-raise for clarity


@resolve_data_path
def load_raster(
    path: str,
    *,
    bands: Optional[List[int]] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    use_dask: bool = False,
    chunks: Optional[Dict[str, int]] = None,
    **kwargs: Any,
) -> Any:  # Return type will be xr.DataArray but we need to import it lazily
    """Load raster file using rioxarray (optionally chunked via Dask)."""
    rioxarray = _get_rioxarray()
    _validate_spatial_params(bounds, crs)

    try:
        open_kwargs = dict(kwargs)
        if use_dask:
            open_kwargs["chunks"] = chunks or {"x": 2048, "y": 2048}
        da = rioxarray.open_rasterio(path, **open_kwargs)

        # Select specific bands if requested
        if bands is not None:
            da = da.sel(band=bands)

        # Apply spatial filtering using rioxarray-aware clip to handle axis order
        if bounds:
            minx, miny, maxx, maxy = bounds
            try:
                da = da.rio.clip_box(minx=minx, miny=miny, maxx=maxx, maxy=maxy)
            except Exception:
                # Fallback to coordinate slice if clip_box unavailable
                da = da.sel(x=slice(minx, maxx), y=slice(miny, maxy))

        # Apply CRS transformation
        if crs and hasattr(da, "rio") and str(da.rio.crs) != str(crs):
            da = da.rio.reproject(crs)

        return da
    except Exception as e:
        _handle_loader_error("load raster", path, e)


@resolve_data_path
def load_graphml(path: str, **kwargs: Any) -> Any:
    """Load NetworkX graph from GraphML file.

    Returns a NetworkX graph object. GraphML is the native format for OSMnx
    and NetworkX graphs.

    Args:
        path: Path to GraphML file
        **kwargs: Additional arguments passed to networkx.read_graphml()

    Returns:
        NetworkX graph (MultiDiGraph, DiGraph, MultiGraph, or Graph depending on file)

    Raises:
        FileNotFoundError: If file doesn't exist
        networkx.NetworkXError: If file is invalid GraphML
    """
    import networkx as nx

    try:
        return nx.read_graphml(path, **kwargs)
    except Exception as e:
        _handle_loader_error("load GraphML", path, e)


@resolve_data_path
def load_csv(path: str, **kwargs: Any) -> pd.DataFrame:
    """Load CSV file."""
    try:
        return pd.read_csv(path, **kwargs)
    except Exception as e:
        _handle_loader_error("load CSV", path, e)


@resolve_data_path
def load_excel(path: str, **kwargs: Any) -> pd.DataFrame:
    """Load Excel file."""
    try:
        return pd.read_excel(path, **kwargs)
    except Exception as e:
        _handle_loader_error("load Excel", path, e)


@resolve_data_path
def load_parquet(path: str, **kwargs: Any) -> pd.DataFrame:
    """Load Parquet/GeoParquet via geopandas for modern, fast loading."""
    try:
        # geopandas.read_parquet handles both regular Parquet and GeoParquet files
        # It automatically detects the format and returns appropriate DataFrame/GeoDataFrame
        return gpd.read_parquet(path, **kwargs)
    except Exception as e:
        _handle_loader_error("load Parquet", path, e)


@resolve_data_path
def load_pickle(
    path: str,
    *,
    compression: Optional[str] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **kwargs: Any,
) -> Any:
    """Load data from pickle file with automatic compression detection."""
    _validate_spatial_params(bounds, crs)

    # Auto-detect compression from file extension if not specified
    if compression is None:
        if path.endswith(".gz"):
            compression = "gzip"
        elif path.endswith(".bz2"):
            compression = "bz2"
        elif path.endswith(".xz") or path.endswith(".lzma"):
            compression = "lzma"
        else:
            compression = "none"

    try:
        # Open with appropriate compression
        if compression == "gzip":
            with gzip.open(path, "rb") as f:
                data = pickle.load(f, **kwargs)
        elif compression == "bz2":
            with bz2.open(path, "rb") as f:
                data = pickle.load(f, **kwargs)
        elif compression == "lzma":
            with lzma.open(path, "rb") as f:
                data = pickle.load(f, **kwargs)
        else:
            # No compression
            with open(path, "rb") as f:
                data = pickle.load(f, **kwargs)

        return _apply_spatial_postprocessing(data, bounds, crs)
    except Exception as e:
        _handle_loader_error("load pickle", path, e)


@resolve_data_path
def load_joblib(
    path: str,
    *,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **kwargs: Any,
) -> Any:
    """Load data from joblib file with spatial post-processing."""
    if joblib is None:
        raise ImportError(
            "joblib is required for joblib loading. Install with: pip install joblib"
        )

    _validate_spatial_params(bounds, crs)

    try:
        data = joblib.load(path, **kwargs)
        return _apply_spatial_postprocessing(data, bounds, crs)
    except Exception as e:
        _handle_loader_error("load joblib", path, e)


@resolve_data_path
def load_json(
    path: str,
    *,
    normalize: bool = False,
    **kwargs: Any,
) -> Union[pd.DataFrame, Any]:
    """Load JSON file with optional normalization."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if normalize:
            return pd.json_normalize(data, **kwargs)
        return data
    except Exception as e:
        _handle_loader_error("load JSON", path, e)


from .osmnx_loaders import load_osmnx_features, load_osmnx_graph
from .overpass_loaders import load_overpass_features

# Register all loaders with metadata
loader_registry.register("pbf", load_pbf, spatial=True, file_extensions=[".pbf"])
loader_registry.register(
    "geojson", load_geojson, spatial=True, file_extensions=[".geojson", ".json"]
)
loader_registry.register(
    "shapefile", load_shapefile, spatial=True, file_extensions=[".shp"]
)
loader_registry.register(
    "geopackage", load_geopackage, spatial=True, file_extensions=[".gpkg"]
)
loader_registry.register(
    "geoparquet", load_geoparquet, spatial=True, file_extensions=[".parquet"]
)
loader_registry.register(
    "raster", load_raster, spatial=True, file_extensions=[".tif", ".tiff"]
)
loader_registry.register(
    "graphml", load_graphml, spatial=True, file_extensions=[".graphml"]
)
loader_registry.register("csv", load_csv, spatial=False, file_extensions=[".csv"])
loader_registry.register(
    "excel", load_excel, spatial=False, file_extensions=[".xlsx", ".xls"]
)
loader_registry.register(
    "parquet", load_parquet, spatial=False, file_extensions=[".parquet"]
)
loader_registry.register("json", load_json, spatial=False, file_extensions=[".json"])
loader_registry.register(
    "pickle",
    load_pickle,
    spatial=False,
    file_extensions=[".pkl", ".pickle", ".pkl.gz", ".pkl.bz2", ".pkl.xz"],
)
loader_registry.register(
    "joblib", load_joblib, spatial=False, file_extensions=[".joblib"]
)
loader_registry.register(
    "osmnx_graph",
    load_osmnx_graph,
    spatial=True,
    supports_bounds=True,
    supports_crs=True,
)
loader_registry.register(
    "osmnx_features",
    load_osmnx_features,
    spatial=True,
    supports_bounds=True,
    supports_crs=True,
)
loader_registry.register(
    "overpass_features",
    load_overpass_features,
    spatial=True,
    supports_bounds=True,
    supports_crs=True,
)

# Backward compatibility: Keep the old LOADERS dictionary
LOADERS = loader_registry.get_all()
