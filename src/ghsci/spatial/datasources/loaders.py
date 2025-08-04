import hashlib
import json
import logging
import os
import time
from typing import Any, Dict, List, Optional, Protocol, Tuple, Union

from fiona.errors import FionaError
import geopandas as gpd
import osmnx as ox
import pandas as pd
import quackosm as qosm
import rasterio

# Configure module logger
logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

# Cache configuration constants
CACHE_DIR = "./cache"
CACHE_ENABLED = True
CACHE_EXPIRY_DAYS = 30
CACHE_COMPRESSION = False  # Set to True for large files

# Ensure cache directory exists
os.makedirs(CACHE_DIR, exist_ok=True)

# Configure OSMnx settings for optimal caching
if ox:
    ox.settings.use_cache = True
    ox.settings.log_console = False
    ox.settings.cache_folder = CACHE_DIR
    ox.settings.data_folder = CACHE_DIR
    ox.settings.downloads_folder = CACHE_DIR
    ox.settings.imgs_folder = CACHE_DIR
    ox.settings.logs_folder = CACHE_DIR

def _generate_cache_key(place: str = None, network_type: str = None, 
                       tags: Dict = None, bounds: Tuple = None, 
                       **kwargs) -> str:
    """Generate deterministic cache key based on input parameters."""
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

def _get_cache_file_path(cache_key: str, file_type: str) -> str:
    """Generate cache file path for given key and type."""
    return os.path.join(CACHE_DIR, f"{cache_key}.{file_type}")

def _is_cache_valid(cache_file: str, max_age_days: int = None) -> bool:
    """Check if cache file exists and is not expired."""
    if not os.path.exists(cache_file):
        return False
    
    if max_age_days is None:
        max_age_days = CACHE_EXPIRY_DAYS
    
    if max_age_days <= 0:
        return True  # No expiry
    
    file_age = time.time() - os.path.getmtime(cache_file)
    max_age_seconds = max_age_days * 24 * 60 * 60
    
    return file_age < max_age_seconds

def _load_from_cache(cache_file: str, file_type: str) -> Any:
    """Load data from cache file with error handling."""
    try:
        if file_type == "graphml":
            if not ox:
                raise ImportError("OSMnx is required for graph loading")
            return ox.load_graphml(cache_file)
        elif file_type == "geojson":
            return gpd.read_file(cache_file)
        else:
            raise ValueError(f"Unsupported cache file type: {file_type}")
    except Exception as e:
        logger.warning(f"Failed to load from cache file {cache_file}: {e}")
        raise

def _save_to_cache(data: Any, cache_file: str, file_type: str) -> bool:
    """Save data to cache with compression if enabled."""
    try:
        if file_type == "graphml":
            if not ox:
                raise ImportError("OSMnx is required for graph saving")
            ox.save_graphml(data, cache_file)
        elif file_type == "geojson":
            data.to_file(cache_file, driver="GeoJSON")
        else:
            raise ValueError(f"Unsupported cache file type: {file_type}")
        
        logger.debug(f"Saved data to cache: {cache_file}")
        return True
    except Exception as e:
        logger.warning(f"Failed to save to cache file {cache_file}: {e}")
        return False

def check_cache_status(place: str = None, network_type: str = None, 
                      tags: Dict = None, bounds: Tuple = None, 
                      **kwargs) -> bool:
    """Check if data is cached for the given parameters."""
    cache_key = _generate_cache_key(place, network_type, tags, bounds, **kwargs)
    
    # Check for both graph and feature cache files
    graph_cache = _get_cache_file_path(cache_key, "graphml")
    feature_cache = _get_cache_file_path(cache_key, "geojson")
    
    return _is_cache_valid(graph_cache) or _is_cache_valid(feature_cache)

def clear_osmnx_cache(place: str = None, network_type: str = None, 
                     cache_type: str = None) -> None:
    """Clear OSMnx cache entries."""
    import shutil
    
    if place and network_type:
        # Clear specific place and network type
        cache_key = _generate_cache_key(place, network_type)
        graph_cache = _get_cache_file_path(cache_key, "graphml")
        feature_cache = _get_cache_file_path(cache_key, "geojson")
        
        for cache_file in [graph_cache, feature_cache]:
            if os.path.exists(cache_file):
                os.remove(cache_file)
                logger.info(f"Cleared cache file: {cache_file}")
    elif place:
        # Clear all cache files for a specific place
        pattern = f"*{place}*"
        for file in os.listdir(CACHE_DIR):
            if place.lower() in file.lower():
                os.remove(os.path.join(CACHE_DIR, file))
                logger.info(f"Cleared cache file: {file}")
    else:
        # Clear entire cache directory
        if os.path.exists(CACHE_DIR):
            shutil.rmtree(CACHE_DIR)
            os.makedirs(CACHE_DIR, exist_ok=True)
            logger.info("Cleared entire OSMnx cache")

def get_cache_info() -> Dict[str, Any]:
    """Get cache statistics and information."""
    if not os.path.exists(CACHE_DIR):
        return {
            'cache_dir': CACHE_DIR,
            'total_files': 0,
            'total_size_mb': 0,
            'cache_types': {}
        }
    
    files = os.listdir(CACHE_DIR)
    total_size = sum(os.path.getsize(os.path.join(CACHE_DIR, f)) for f in files)
    
    # Count by file type
    cache_types = {}
    for file in files:
        ext = file.split('.')[-1] if '.' in file else 'unknown'
        cache_types[ext] = cache_types.get(ext, 0) + 1
    
    return {
        'cache_dir': CACHE_DIR,
        'total_files': len(files),
        'total_size_mb': round(total_size / (1024 * 1024), 2),
        'cache_types': cache_types
    }

# Loader protocol definition
class LoaderProtocol(Protocol):
    """
    Protocol for loader functions.
    First positional arg: primary input (path, place, etc.).
    Keyword-only args: bounds, crs, and additional loader-specific kwargs.
    Returns Any (GeoDataFrame, DataArray, DataFrame, etc.).
    """
    def __call__(
        self,
        *args: Any,
        bounds: Optional[Tuple[float, float, float, float]] = None,
        crs: Optional[Union[str, int]] = None,
        **kwargs: Any,
    ) -> Any:
        ...

# GeoPandas-based loader helper
def _load_geopandas_format(
    path: str,
    reader: Any,
    *,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **reader_kwargs: Any,
) -> gpd.GeoDataFrame:
    try:
        gdf = reader(path, **reader_kwargs)
        if 'geometry' in gdf.columns:
            gdf.set_geometry('geometry', inplace=True)
        if bounds:
            minx, miny, maxx, maxy = bounds
            gdf = gdf.cx[minx:maxx, miny:maxy]
        if crs:
            # Only transform if current CRS is different from target
            current_crs = getattr(gdf, 'crs', None)
            if current_crs is not None and str(current_crs) != str(crs):
                gdf = gdf.to_crs(crs)
        return gdf
    except (FionaError, IOError) as e:
        logger.exception("Failed to load geospatial file %s", path)
        raise RuntimeError(f"Failed to load file {path}: {e}") from e

# File-based loaders
def load_geojson(
    path: str,
    *,
    layer: Optional[str] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **kwargs: Any,
) -> gpd.GeoDataFrame:
    return _load_geopandas_format(path, gpd.read_file, layer=layer, bounds=bounds, crs=crs, **kwargs)

def load_shapefile(
    path: str,
    *,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **kwargs: Any,
) -> gpd.GeoDataFrame:
    return _load_geopandas_format(path, gpd.read_file, bounds=bounds, crs=crs, **kwargs)

def load_geopackage(
    path: str,
    *,
    layer: Optional[str] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **kwargs: Any,
) -> gpd.GeoDataFrame:
    return _load_geopandas_format(path, gpd.read_file, layer=layer, bounds=bounds, crs=crs, **kwargs)

def load_geoparquet(
    path: str,
    *,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    engine: Optional[str] = None,
    **kwargs: Any,
) -> gpd.GeoDataFrame:
    return _load_geopandas_format(path, gpd.read_parquet, bounds=bounds, crs=crs, engine=engine, **kwargs)

def load_pbf(
    path: str,
    *,
    tags: Optional[Dict[str, Union[str, List[str]]]] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    quackosm_kwargs: Optional[Dict[str, Any]] = None,
) -> gpd.GeoDataFrame:
    if not qosm:
        raise ImportError("QuackOSM is required for PBF loading")
    
    try:
        # Configure QuackOSM
        qosm_kwargs = quackosm_kwargs or {}
        if tags:
            qosm_kwargs['tags'] = tags
        
        # Load data
        gdf = qosm.read_osm_pbf(path, **qosm_kwargs)
        
        # Apply bounds filtering if provided
        if bounds:
            minx, miny, maxx, maxy = bounds
            gdf = gdf.cx[minx:maxx, miny:maxy]
        
        # Apply CRS transformation if provided
        if crs:
            current_crs = getattr(gdf, 'crs', None)
            if current_crs is not None and str(current_crs) != str(crs):
                gdf = gdf.to_crs(crs)
        
        return gdf
    except Exception as e:
        logger.exception("Failed to load PBF file %s", path)
        raise RuntimeError(f"Failed to load PBF file {path}: {e}") from e

def load_raster(
    path: str,
    *,
    bands: Optional[List[int]] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
):
    try:
        import xarray as xr
    except ImportError:
        raise ImportError("Xarray is required for raster loading")
    
    try:
        with rasterio.open(path) as src:
            # Read all bands if not specified
            if bands is None:
                bands = list(range(1, src.count + 1))
            
            # Read data
            data = src.read(bands)
            
            # Create coordinates
            coords = {
                'band': bands,
                'y': src.y,
                'x': src.x
            }
            
            # Create DataArray
            da = xr.DataArray(
                data,
                coords=coords,
                dims=('band', 'y', 'x'),
                attrs=src.tags()
            )
            
            # Apply bounds if provided
            if bounds:
                minx, miny, maxx, maxy = bounds
                da = da.sel(x=slice(minx, maxx), y=slice(miny, maxy))
            
            # Apply CRS transformation if provided
            if crs and str(src.crs) != str(crs):
                # Note: CRS transformation for rasters is complex
                # This is a simplified approach
                logger.warning("CRS transformation for rasters is not fully implemented")
            
            return da
    except Exception as e:
        logger.exception("Failed to load raster file %s", path)
        raise RuntimeError(f"Failed to load raster file {path}: {e}") from e

def load_csv(path: str, **kwargs: Any) -> pd.DataFrame:
    return pd.read_csv(path, **kwargs)

def load_excel(path: str, **kwargs: Any) -> pd.DataFrame:
    return pd.read_excel(path, **kwargs)

def load_parquet(path: str, **kwargs: Any) -> pd.DataFrame:
    return pd.read_parquet(path, **kwargs)

def load_json(
    path: str,
    *,
    normalize: bool = False,
    **kwargs: Any,
) -> Union[pd.DataFrame, Any]:
    with open(path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    if normalize:
        return pd.json_normalize(data, **kwargs)
    return data

# OSMnx-based loaders
def _postprocess_gdf(
    gdf: gpd.GeoDataFrame,
    bounds: Optional[Tuple[float, float, float, float]],
    crs: Optional[Union[str, int]],
) -> gpd.GeoDataFrame:
    if bounds:
        minx, miny, maxx, maxy = bounds
        gdf = gdf.cx[minx:maxx, miny:maxy]
    if crs:
        # Only transform if current CRS is different from target
        current_crs = getattr(gdf, 'crs', None)
        if current_crs is not None and str(current_crs) != str(crs):
            gdf = gdf.to_crs(crs)
    return gdf

def load_osmnx_graph(
    place: str,
    *,
    network_type: str = 'drive',
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    use_cache: bool = True,
    cache_expiry_days: int = None,
    force_refresh: bool = False,
    **kwargs: Any,
) -> Any:
    """
    Load OSMnx graph with optional caching.
    
    Args:
        place: Place name or query string
        network_type: Type of network ('drive', 'walk', 'bike', etc.)
        bounds: Optional bounding box for truncation
        crs: Optional CRS for projection
        use_cache: Whether to use caching (default: True)
        cache_expiry_days: Cache expiry in days (default: from config)
        force_refresh: Force download even if cached (default: False)
        **kwargs: Additional OSMnx parameters
    
    Returns:
        NetworkX MultiDiGraph or similar graph object
    """
    if not ox:
        raise ImportError("OSMnx is required for graph loading")
    
    # Generate cache key
    cache_key = _generate_cache_key(place, network_type, bounds=bounds, **kwargs)
    cache_file = _get_cache_file_path(cache_key, "graphml")
    
    # Try cache first (if enabled and not forcing refresh)
    if use_cache and not force_refresh:
        try:
            if _is_cache_valid(cache_file, cache_expiry_days):
                G = _load_from_cache(cache_file, "graphml")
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
                _save_to_cache(G, cache_file, "graphml")
                logger.info(f"Saved graph to cache: {len(G.nodes)} nodes, {len(G.edges)} edges")
            except Exception as e:
                logger.warning(f"Failed to save to cache: {e}")
        
        return G
        
    except Exception as e:
        logger.error(f"Failed to download graph for {place}: {e}")
        raise

def load_osmnx_features(
    place: Optional[str] = None,
    *,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    tags: Dict[str, Union[str, bool]] = None,
    crs: Optional[Union[str, int]] = None,
    use_cache: bool = True,
    cache_expiry_days: int = None,
    force_refresh: bool = False,
    **kwargs: Any,
) -> gpd.GeoDataFrame:
    """
    Load OSMnx features with optional caching.
    
    Args:
        place: Place name (optional if bounds provided)
        bounds: Optional bounding box
        tags: OSM tags to filter features
        crs: Optional CRS for projection
        use_cache: Whether to use caching (default: True)
        cache_expiry_days: Cache expiry in days (default: from config)
        force_refresh: Force download even if cached (default: False)
        **kwargs: Additional OSMnx parameters
    
    Returns:
        GeoDataFrame with OSM features
    """
    if not ox:
        raise ImportError("OSMnx is required for features loading")
    
    # Generate cache key
    cache_key = _generate_cache_key(place, tags=tags, bounds=bounds, **kwargs)
    cache_file = _get_cache_file_path(cache_key, "geojson")
    
    # Try cache first (if enabled and not forcing refresh)
    if use_cache and not force_refresh:
        try:
            if _is_cache_valid(cache_file, cache_expiry_days):
                gdf = _load_from_cache(cache_file, "geojson")
                logger.info(f"Loaded features from cache: {len(gdf)} features")
                
                # Apply post-processing
                return _postprocess_gdf(gdf, bounds, crs)
        except Exception as e:
            logger.warning(f"Failed to load from cache: {e}")
    
    # Download from OSM
    logger.info(f"Downloading features for {place or 'bounds'} from OSM...")
    try:
        if bounds is not None:
            left, bottom, right, top = bounds
            gdf = ox.features_from_bbox((left, bottom, right, top), tags=tags or {}, **kwargs)
        elif place:
            gdf = ox.features_from_place(place, tags=tags or {}, **kwargs)
        else:
            raise ValueError("Either 'place' or 'bounds' must be provided")
        
        # Apply post-processing
        gdf = _postprocess_gdf(gdf, bounds, crs)
        
        # Save to cache (if enabled)
        if use_cache:
            try:
                _save_to_cache(gdf, cache_file, "geojson")
                logger.info(f"Saved features to cache: {len(gdf)} features")
            except Exception as e:
                logger.warning(f"Failed to save to cache: {e}")
        
        return gdf
        
    except Exception as e:
        # Handle OSMnx-specific errors
        if "InsufficientResponseError" in str(type(e).__name__) or "No matching features" in str(e):
            logger.warning(f"No features found for {place or 'bounds'}: {e}")
            return gpd.GeoDataFrame(columns=['geometry'])
        else:
            logger.error(f"Failed to download features: {e}")
            raise

# Registry of loaders
LOADERS: Dict[str, LoaderProtocol] = {
    'pbf': load_pbf,
    'geojson': load_geojson,
    'shapefile': load_shapefile,
    'geopackage': load_geopackage,
    'geoparquet': load_geoparquet,
    'raster': load_raster,
    'csv': load_csv,
    'excel': load_excel,
    'parquet': load_parquet,
    'json': load_json,
    'osmnx_graph': load_osmnx_graph,
    'osmnx_features': load_osmnx_features,
}  # type: ignore
