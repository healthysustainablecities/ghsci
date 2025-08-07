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
from pathlib import Path
import pickle
import shutil
import time
from typing import Any, Callable, Dict, List, Optional, Protocol, Tuple, Union

# Third-party imports (lightweight)
from fiona.errors import FionaError
import geopandas as gpd
import pandas as pd

# Optional imports (lightweight)
try:
    import joblib
except ImportError:
    joblib = None


# Lazy import functions for heavy dependencies
def _get_rioxarray():
    """Lazy import of rioxarray."""
    try:
        import rioxarray
        return rioxarray
    except ImportError:
        raise ImportError("rioxarray is required for raster loading. Install with: pip install rioxarray")


def _get_xarray():
    """Lazy import of xarray."""
    try:
        import xarray as xr
        return xr
    except ImportError:
        raise ImportError("xarray is required for raster loading. Install with: pip install xarray")


def _get_quackosm():
    """Lazy import of quackosm."""
    try:
        import quackosm as qosm
        return qosm
    except ImportError:
        raise ImportError("QuackOSM is required for PBF loading. Install with: pip install quackosm")


def _get_osmnx():
    """Lazy import of osmnx."""
    try:
        import osmnx as ox
        return ox
    except ImportError:
        raise ImportError("OSMnx is required for network loading. Install with: pip install osmnx")





# Loader protocol definition
class LoaderProtocol(Protocol):
    """Protocol for loader functions.
    
    Spatial loaders support bounds and crs parameters for spatial filtering and transformation.
    Non-spatial loaders ignore these parameters gracefully.
    """
    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        ...


# Constants
CACHE_DIR = "./cache"
CACHE_ENABLED = True
CACHE_EXPIRY_DAYS = 30
CACHE_COMPRESSION = False

# File format mappings
SPATIAL_FORMATS = {'geojson', 'shapefile', 'geopackage', 'geoparquet', 'pbf', 'raster'}
NON_SPATIAL_FORMATS = {'csv', 'excel', 'parquet', 'json', 'pickle', 'joblib'}
NETWORK_FORMATS = {'osmnx_graph', 'osmnx_features'}


# Configure module logger
logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


# Cache Manager Class
class CacheManager:
    """Manages caching operations for loaders."""
    
    def __init__(self, cache_dir: str = CACHE_DIR):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(exist_ok=True)
    
    def get_cache_path(self, key: str, format: str) -> Path:
        """Generate cache file path."""
        return self.cache_dir / f"{key}.{format}"
    
    def is_valid(self, path: Path, max_age_days: Optional[int] = None) -> bool:
        """Check if cache file exists and is valid."""
        if not path.exists():
            return False
        
        if max_age_days is None:
            max_age_days = CACHE_EXPIRY_DAYS
        
        if max_age_days <= 0:
            return True  # No expiry
        
        file_age = time.time() - path.stat().st_mtime
        max_age_seconds = max_age_days * 24 * 60 * 60
        
        return file_age < max_age_seconds
    
    def load(self, path: Path, format: str) -> Any:
        """Load data from cache file."""
        try:
            if format == "graphml":
                ox = _get_osmnx()
                return ox.load_graphml(str(path))
            elif format == "geojson":
                return gpd.read_file(str(path))
            else:
                raise ValueError(f"Unsupported cache file type: {format}")
        except Exception as e:
            logger.warning(f"Failed to load from cache file {path}: {e}")
            raise
    
    def save(self, data: Any, path: Path, format: str) -> bool:
        """Save data to cache file."""
        try:
            if format == "graphml":
                ox = _get_osmnx()
                ox.save_graphml(data, str(path))
            elif format == "geojson":
                data.to_file(str(path), driver="GeoJSON")
            else:
                raise ValueError(f"Unsupported cache file type: {format}")
            
            logger.debug(f"Saved data to cache: {path}")
            return True
        except Exception as e:
            logger.warning(f"Failed to save to cache file {path}: {e}")
            return False
    
    def clear(self, place: Optional[str] = None, network_type: Optional[str] = None) -> None:
        """Clear cache entries."""
        if place and network_type:
            # Clear specific place and network type
            cache_key = _generate_cache_key(place, network_type)
            graph_cache = self.get_cache_path(cache_key, "graphml")
            feature_cache = self.get_cache_path(cache_key, "geojson")
            
            for cache_file in [graph_cache, feature_cache]:
                if cache_file.exists():
                    cache_file.unlink()
                    logger.info(f"Cleared cache file: {cache_file}")
        elif place:
            # Clear all cache files for a specific place
            for file in self.cache_dir.iterdir():
                if place.lower() in file.name.lower():
                    file.unlink()
                    logger.info(f"Cleared cache file: {file}")
        else:
            # Clear entire cache directory
            if self.cache_dir.exists():
                shutil.rmtree(self.cache_dir)
                self.cache_dir.mkdir(exist_ok=True)
                logger.info("Cleared entire cache")
    
    def get_info(self) -> Dict[str, Any]:
        """Get cache statistics and file information."""
        if not self.cache_dir.exists():
            return {
                'cache_dir': str(self.cache_dir),
                'total_files': 0,
                'total_size_mb': 0,
                'cache_types': {}
            }
        
        files = list(self.cache_dir.iterdir())
        total_size = sum(f.stat().st_size for f in files)
        
        # Count by file type
        cache_types = {}
        for file in files:
            ext = file.suffix[1:] if file.suffix else 'unknown'
            cache_types[ext] = cache_types.get(ext, 0) + 1
        
        return {
            'cache_dir': str(self.cache_dir),
            'total_files': len(files),
            'total_size_mb': round(total_size / (1024 * 1024), 2),
            'cache_types': cache_types
        }


# Enhanced Loader Registry
class LoaderRegistry:
    """Registry for loader functions with metadata."""
    
    def __init__(self):
        self._loaders: Dict[str, LoaderProtocol] = {}
        self._metadata: Dict[str, Dict[str, Any]] = {}
    
    def register(self, name: str, loader: LoaderProtocol, 
                spatial: bool = False, file_extensions: Optional[List[str]] = None,
                supports_bounds: Optional[bool] = None, supports_crs: Optional[bool] = None) -> None:
        """Register a loader function with metadata."""
        self._loaders[name] = loader
        self._metadata[name] = {
            'spatial': spatial,
            'file_extensions': file_extensions or [],
            'supports_bounds': supports_bounds if supports_bounds is not None else spatial,
            'supports_crs': supports_crs if supports_crs is not None else spatial
        }
    
    def get(self, name: str) -> Optional[LoaderProtocol]:
        """Get a loader function by name."""
        return self._loaders.get(name)
    
    def get_metadata(self, name: str) -> Optional[Dict[str, Any]]:
        """Get metadata for a loader."""
        return self._metadata.get(name)
    
    def list_spatial(self) -> List[str]:
        """List all spatial loaders."""
        return [name for name, meta in self._metadata.items() if meta['spatial']]
    
    def list_non_spatial(self) -> List[str]:
        """List all non-spatial loaders."""
        return [name for name, meta in self._metadata.items() if not meta['spatial']]
    
    def supports_format(self, name: str, extension: str) -> bool:
        """Check if a loader supports a file extension."""
        return extension in self._metadata.get(name, {}).get('file_extensions', [])
    
    def get_all(self) -> Dict[str, LoaderProtocol]:
        """Get all registered loaders."""
        return self._loaders.copy()
    
    def get_all_metadata(self) -> Dict[str, Dict[str, Any]]:
        """Get all loader metadata."""
        return self._metadata.copy()


# Global instances
cache_manager = CacheManager()
loader_registry = LoaderRegistry()


# Utility Functions
def _resolve_data_path(path: str) -> Path:
    """Resolve path relative to config data directory, or use absolute path as-is."""
    path_obj = Path(path)
    
    if path_obj.is_absolute():
        return path_obj
    
    # Import here to avoid circular imports
    try:
        from ghsci.settings import config
        return config.data_dir / path_obj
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


def _generate_cache_key(place: Optional[str] = None, network_type: Optional[str] = None, 
                       tags: Optional[Dict] = None, bounds: Optional[Tuple] = None, 
                       **kwargs) -> str:
    """Generate cache key from parameters."""
    # Create a dictionary of all parameters for hashing
    params = {
        'place': place,
        'network_type': network_type,
        'tags': tags,
        'bounds': bounds,
        **kwargs
    }
    
    # Convert to JSON string for consistent hashing
    param_str = json.dumps(params, sort_keys=True, default=str)
    
    # Generate hash
    hash_obj = hashlib.md5(param_str.encode('utf-8'))
    return hash_obj.hexdigest()[:16]  # Use first 16 characters


def _apply_spatial_postprocessing(
    data: Any,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
) -> Any:
    """Apply bounds filtering and CRS transformation to spatial data."""
    if hasattr(data, 'cx') and bounds:
        minx, miny, maxx, maxy = bounds
        data = data.cx[minx:maxx, miny:maxy]
    
    if hasattr(data, 'to_crs') and crs:
        current_crs = getattr(data, 'crs', None)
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
            raise ValueError("Invalid bounds: min coordinates must be less than max coordinates")
    
    if crs is not None:
        if not isinstance(crs, (str, int)):
            raise ValueError("CRS must be a string or integer")


# Configure OSMnx settings for optimal caching (lazy)
def _configure_osmnx():
    """Configure OSMnx settings for optimal caching."""
    try:
        ox = _get_osmnx()
        ox.settings.use_cache = True
        ox.settings.log_console = False
        ox.settings.cache_folder = CACHE_DIR
        ox.settings.data_folder = CACHE_DIR
        ox.settings.downloads_folder = CACHE_DIR
        ox.settings.imgs_folder = CACHE_DIR
        ox.settings.logs_folder = CACHE_DIR
    except ImportError:
        # OSMnx not available, skip configuration
        pass


# GeoPandas-based loader helper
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
        if 'geometry' in gdf.columns:
            gdf.set_geometry('geometry', inplace=True)
        
        return _apply_spatial_postprocessing(gdf, bounds, crs)
    except (FionaError, IOError) as e:
        _handle_loader_error("load", path, e)


# File-based loaders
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
    return _load_geopandas_format(path, gpd.read_file, layer=layer, bounds=bounds, crs=crs, **kwargs)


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
    return _load_geopandas_format(path, gpd.read_file, layer=layer, bounds=bounds, crs=crs, **kwargs)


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
    return _load_geopandas_format(path, gpd.read_parquet, bounds=bounds, crs=crs, engine=engine, **kwargs)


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
    
    Note:
        Returns empty GeoDataFrame if no features found.
    """
    qosm = _get_quackosm()
    _validate_spatial_params(bounds, crs)
    
    try:
        # Configure QuackOSM
        qosm_kwargs = quackosm_kwargs or {}
        if tags:
            qosm_kwargs['tags_filter'] = tags
        
        # Load data
        gdf = qosm.convert_pbf_to_geodataframe(path, **qosm_kwargs)
        
        # Warn if no features found
        if len(gdf) == 0:
            logger.warning(f"No features found for tags {tags} in {path}")
        
        return _apply_spatial_postprocessing(gdf, bounds, crs)
    except Exception as e:
        _handle_loader_error("load PBF", path, e)


@resolve_data_path
def load_raster(
    path: str,
    *,
    bands: Optional[List[int]] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **kwargs: Any,
) -> Any:  # Return type will be xr.DataArray but we need to import it lazily
    """Load raster file using rioxarray."""
    rioxarray = _get_rioxarray()
    _validate_spatial_params(bounds, crs)
    
    try:
        da = rioxarray.open_rasterio(path, **kwargs)
        
        # Select specific bands if requested
        if bands is not None:
            da = da.sel(band=bands)
        
        # Apply spatial filtering
        if bounds:
            minx, miny, maxx, maxy = bounds
            da = da.sel(x=slice(minx, maxx), y=slice(miny, maxy))
        
        # Apply CRS transformation
        if crs and hasattr(da, 'rio') and str(da.rio.crs) != str(crs):
            da = da.rio.reproject(crs)
        
        return da
    except Exception as e:
        _handle_loader_error("load raster", path, e)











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
    """Load Parquet file."""
    try:
        return pd.read_parquet(path, **kwargs)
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
        if path.endswith('.gz'):
            compression = 'gzip'
        elif path.endswith('.bz2'):
            compression = 'bz2'
        elif path.endswith('.xz') or path.endswith('.lzma'):
            compression = 'lzma'
        else:
            compression = 'none'
    
    try:
        # Open with appropriate compression
        if compression == 'gzip':
            with gzip.open(path, 'rb') as f:
                data = pickle.load(f, **kwargs)
        elif compression == 'bz2':
            with bz2.open(path, 'rb') as f:
                data = pickle.load(f, **kwargs)
        elif compression == 'lzma':
            with lzma.open(path, 'rb') as f:
                data = pickle.load(f, **kwargs)
        else:
            # No compression
            with open(path, 'rb') as f:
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
        raise ImportError("joblib is required for joblib loading. Install with: pip install joblib")
    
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
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if normalize:
            return pd.json_normalize(data, **kwargs)
        return data
    except Exception as e:
        _handle_loader_error("load JSON", path, e)


# OSMnx-based loaders
def load_osmnx_graph(
    place: str,
    *,
    network_type: str = 'walk',
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    use_cache: bool = True,
    cache_expiry_days: Optional[int] = None,
    force_refresh: bool = False,
    **kwargs: Any,
) -> Any:
    """Load OSMnx network graph with caching.
    
    Args:
        place: Place name (required)
        network_type: Network type ('drive', 'walk', 'bike', etc.)
        bounds: Bounding box for truncation
        crs: Target coordinate reference system
        use_cache: Enable caching
        cache_expiry_days: Cache expiration in days
        force_refresh: Force fresh download
        **kwargs: Additional OSMnx parameters
    
    Returns:
        NetworkX MultiDiGraph
    
    Raises:
        ValueError: If place is invalid or network not found
        RuntimeError: If download fails
    """
    ox = _get_osmnx()
    _validate_spatial_params(bounds, crs)
    
    # Configure OSMnx settings on first use
    _configure_osmnx()
    
    # Validate that place is provided (fail fast)
    if not place or not place.strip():
        raise ValueError(
            "Place parameter is required and cannot be empty. "
            "Examples: 'Moncalieri, Italy', 'Turin, Piedmont, Italy'"
        )
    
    # Generate cache key
    cache_key = _generate_cache_key(place, network_type, bounds=bounds, **kwargs)
    cache_file = cache_manager.get_cache_path(cache_key, "graphml")
    
    # Try cache first (if enabled and not forcing refresh)
    if use_cache and not force_refresh:
        try:
            if cache_manager.is_valid(cache_file, cache_expiry_days):
                G = cache_manager.load(cache_file, "graphml")
                logger.info(f"Loaded graph from cache: {len(G.nodes)} nodes, {len(G.edges)} edges")
                
                # Apply post-processing (bounds, CRS) to cached data
                if bounds:
                    G = ox.truncate.truncate_graph_bbox(G, *bounds)
                if crs:
                    G = ox.project_graph(G, to_crs=crs)
                
                return G
        except Exception as e:
            logger.warning(f"Failed to load from cache: {e}")
    
    # Download from OSM
    logger.info(f"Downloading graph for {place} ({network_type}) from OSM...")
    try:
        G = ox.graph_from_place(place, network_type=network_type, **kwargs)
        
        # Apply post-processing
        if bounds:
            G = ox.truncate.truncate_graph_bbox(G, *bounds)
        if crs:
            G = ox.project_graph(G, to_crs=crs)
        
        # Save to cache (if enabled)
        if use_cache:
            try:
                cache_manager.save(G, cache_file, "graphml")
                logger.info(f"Saved graph to cache: {len(G.nodes)} nodes, {len(G.edges)} edges")
            except Exception as e:
                logger.warning(f"Failed to save to cache: {e}")
        
        return G
        
    except Exception as e:
        if "InsufficientResponseError" in str(type(e).__name__) or "No matching features" in str(e):
            error_msg = (
                f"No OSM network found for '{place}' with network_type '{network_type}'. "
                "Possible causes: place doesn't exist, no road data, or API unavailable. "
                f"Error: {e}"
            )
            raise ValueError(error_msg) from e
        elif "geocoder" in str(e).lower() or "nominatim" in str(e).lower():
            error_msg = (
                f"Could not geocode place '{place}'. "
                "Check spelling or use more specific format (e.g., 'Moncalieri, Turin, Italy'). "
                f"Error: {e}"
            )
            raise ValueError(error_msg) from e
        else:
            error_msg = f"Failed to download OSM network for '{place}': {e}"
            raise RuntimeError(error_msg) from e


def load_osmnx_features(
    place: Optional[str] = None,
    *,
    tags: Dict[str, Union[str, bool]],
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    use_cache: bool = True,
    cache_expiry_days: Optional[int] = None,
    force_refresh: bool = False,
    **kwargs: Any,
) -> gpd.GeoDataFrame:
    """Load OSMnx features with caching.
    
    Args:
        place: Place name (optional if bounds provided)
        tags: OSM tags to filter features (required)
        bounds: Bounding box (takes precedence over place)
        crs: Target coordinate reference system
        use_cache: Enable caching
        cache_expiry_days: Cache expiration in days
        force_refresh: Force fresh download
        **kwargs: Additional OSMnx parameters
    
    Returns:
        GeoDataFrame with OSM features
    
    Raises:
        ValueError: If tags is empty or no features found
        RuntimeError: If download fails
    
    Note:
        Bounds take precedence over place if both provided.
    """
    ox = _get_osmnx()
    _validate_spatial_params(bounds, crs)
    
    # Configure OSMnx settings on first use
    _configure_osmnx()
    
    if not tags:
        raise ValueError(
            "Tags parameter is required and cannot be empty. "
            "Examples: {'building': True}, {'highway': True}, {'amenity': True}"
        )
    
    cache_key = _generate_cache_key(place, tags=tags, bounds=bounds, **kwargs)
    cache_file = cache_manager.get_cache_path(cache_key, "geojson")
    
    # Try cache first (if enabled and not forcing refresh)
    if use_cache and not force_refresh:
        try:
            if cache_manager.is_valid(cache_file, cache_expiry_days):
                gdf = cache_manager.load(cache_file, "geojson")
                logger.info(f"Loaded features from cache: {len(gdf)} features")
                
                # Apply post-processing
                return _apply_spatial_postprocessing(gdf, bounds, crs)
        except Exception as e:
            logger.warning(f"Failed to load from cache: {e}")
    
    # Download from OSM
    logger.info(f"Downloading features for {place or 'bounds'} from OSM...")
    try:
        if bounds is not None:
            # Warn if both bounds and place are provided
            if place:
                logger.warning(
                    f"Both bounds and place provided. Using bounds {bounds}, ignoring place '{place}'."
                )
            left, bottom, right, top = bounds
            gdf = ox.features_from_bbox((left, bottom, right, top), tags=tags, **kwargs)
        elif place:
            gdf = ox.features_from_place(place, tags=tags, **kwargs)
        else:
            raise ValueError("Either place or bounds must be provided")
        
        # Apply post-processing
        gdf = _apply_spatial_postprocessing(gdf, bounds, crs)
        
        # Save to cache (if enabled)
        if use_cache:
            try:
                cache_manager.save(gdf, cache_file, "geojson")
                logger.info(f"Saved features to cache: {len(gdf)} features")
            except Exception as e:
                logger.warning(f"Failed to save to cache: {e}")
        
        return gdf
        
    except Exception as e:
        if isinstance(e, ValueError):
            raise  # Re-raise ValueError directly
        elif "InsufficientResponseError" in str(type(e).__name__) or "No matching features" in str(e):
            error_msg = (
                f"No OSM features found for '{place or 'bounds'}' with tags {tags}. "
                f"Possible causes: no data available or API error. Error: {e}"
            )
            raise ValueError(error_msg) from e
        else:
            error_msg = f"Failed to download OSM features: {e}"
            raise RuntimeError(error_msg) from e


# Register all loaders with metadata
loader_registry.register('pbf', load_pbf, spatial=True, file_extensions=['.pbf'])
loader_registry.register('geojson', load_geojson, spatial=True, file_extensions=['.geojson', '.json'])
loader_registry.register('shapefile', load_shapefile, spatial=True, file_extensions=['.shp'])
loader_registry.register('geopackage', load_geopackage, spatial=True, file_extensions=['.gpkg'])
loader_registry.register('geoparquet', load_geoparquet, spatial=True, file_extensions=['.parquet'])
loader_registry.register('raster', load_raster, spatial=True, file_extensions=['.tif', '.tiff'])
loader_registry.register('csv', load_csv, spatial=False, file_extensions=['.csv'])
loader_registry.register('excel', load_excel, spatial=False, file_extensions=['.xlsx', '.xls'])
loader_registry.register('parquet', load_parquet, spatial=False, file_extensions=['.parquet'])
loader_registry.register('json', load_json, spatial=False, file_extensions=['.json'])
loader_registry.register('pickle', load_pickle, spatial=False, file_extensions=['.pkl', '.pickle', '.pkl.gz', '.pkl.bz2', '.pkl.xz'])
loader_registry.register('joblib', load_joblib, spatial=False, file_extensions=['.joblib'])
loader_registry.register('osmnx_graph', load_osmnx_graph, spatial=True, supports_bounds=True, supports_crs=True)
loader_registry.register('osmnx_features', load_osmnx_features, spatial=True, supports_bounds=True, supports_crs=True)

# Backward compatibility: Keep the old LOADERS dictionary
LOADERS = loader_registry.get_all()

# Convenience functions for cache management
def check_cache_status(place: Optional[str] = None, network_type: Optional[str] = None, 
                      tags: Optional[Dict] = None, bounds: Optional[Tuple] = None, 
                      **kwargs) -> bool:
    """Check if data exists in cache for given parameters."""
    cache_key = _generate_cache_key(place, network_type, tags, bounds, **kwargs)
    
    # Check for both graph and feature cache files
    graph_cache = cache_manager.get_cache_path(cache_key, "graphml")
    feature_cache = cache_manager.get_cache_path(cache_key, "geojson")
    
    return cache_manager.is_valid(graph_cache) or cache_manager.is_valid(feature_cache)


def clear_osmnx_cache(place: Optional[str] = None, network_type: Optional[str] = None) -> None:
    """Clear OSMnx cache entries by place, network type, or all."""
    cache_manager.clear(place, network_type)


def get_cache_info() -> Dict[str, Any]:
    """Get cache statistics and file information."""
    return cache_manager.get_info()
