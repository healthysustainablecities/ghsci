"""Population raster data loading for GHS-POP datasets."""

import logging
from typing import Optional, Tuple, Union, List

try:
    import xarray as xr
    import rioxarray
    DataArray = xr.DataArray
except ImportError as e:
    raise ImportError(f"Required packages missing. Install with: pip install xarray rioxarray") from e

try:
    import geopandas as gpd
    import shapely.geometry
    from shapely.geometry import box
except ImportError:
    gpd = None
    shapely = None
    box = None

try:
    from pyproj import CRS
except ImportError:
    CRS = None

try:
    import json
except ImportError:
    json = None

from ghsci.caching import cache, cache_key
from ghsci.spatial.datasources.loaders import load_raster

logger = logging.getLogger(__name__)

# Public API
__all__ = [
    'load_ghs_pop',
    'load_population_density_local',
    'load_population_density',
    'clear_population_cache',
    'reset_population_cache',
    'population_cache_info'
]

# GHS-POP configuration constants
VALID_YEARS = [1975, 1980, 1985, 1990, 1995, 2000, 2005, 2010, 2015, 2020, 2025, 2030]
VALID_RESOLUTIONS = ["3ss", "30ss"]
GHS_BASE_URL = "https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/GHS_POP_GLOBE_R2023A"
GRID_SIZE = {'rows': 18, 'cols': 36}  # Standard GHS 10° x 10° grid


def load_ghs_pop(
    geometry: Union[
        Tuple[float, float, float, float],     # bounds tuple  
        'shapely.geometry.Polygon',            # shapely polygon
        'shapely.geometry.MultiPolygon',       # shapely multipolygon
        'gpd.GeoDataFrame',                    # geodataframe
        dict,                                  # geojson dict
        str                                    # geojson string or file path
    ],
    *,
    crs: Optional[Union[str, int]] = None,
    year: int = 2025,
    resolution: str = "3ss",
    use_cache: bool = True,
    cache_expiry_days: Optional[int] = None,
    force_refresh: bool = False,
) -> DataArray:
    """Load GHS-POP data for specified geometry.
    
    Args:
        geometry: Boundary geometry (bounds tuple, shapely, geodataframe, geojson)
        crs: CRS specification - REQUIRED for tuple bounds, optional for others
        year: Population data year (1975-2030, 5-year intervals)  
        resolution: "3ss" (100m) or "30ss" (1km)
        use_cache: Enable caching (default: True)
        cache_expiry_days: Cache expiration in days (default: 30)
        force_refresh: Force fresh download, skip cache (default: False)
    
    Returns:
        xarray.DataArray with population data in same CRS as input geometry
    
    Raises:
        ValueError: If tuple bounds provided without CRS parameter
        ValueError: If geometry has no CRS information
        ImportError: If required packages (geopandas, shapely) not installed for geometry inputs
    """
    # Skip cache if requested
    if not use_cache:
        return _load_population_data(geometry, crs, year, resolution)
    
    # Generate cache key
    key = _generate_cache_key(geometry, crs, year, resolution)
    
    # Get from cache or load fresh
    return cache.get(
        key,
        lambda: _load_population_data(geometry, crs, year, resolution),
        max_age_days=cache_expiry_days,
        force_refresh=force_refresh
    )


def _load_population_data(geometry, crs, year, resolution):
    """Load population data without caching (internal function)."""
    # Validate inputs
    if year not in VALID_YEARS:
        raise ValueError(f"Year must be one of {VALID_YEARS}")
    if resolution not in VALID_RESOLUTIONS:
        raise ValueError(f"Resolution must be one of {VALID_RESOLUTIONS}")
    
    # Extract geometry and CRS info using native methods
    shapely_geom, input_crs = _extract_geometry_and_crs(geometry, crs)
    
    # Get WGS84 bounds for GHS-POP download (transform only if needed)
    wgs84_bounds = _get_wgs84_bounds(shapely_geom, input_crs)
    
    # Validate WGS84 bounds
    minx, miny, maxx, maxy = wgs84_bounds
    if not (-180 <= minx <= 180 and -180 <= maxx <= 180 and -90 <= miny <= 90 and -90 <= maxy <= 90):
        raise ValueError(f"Geometry bounds outside valid range: {wgs84_bounds}")
    
    # Calculate required tiles
    tiles = _calculate_tiles(wgs84_bounds)
    if not tiles:
        raise ValueError(f"No tiles found for bounds {wgs84_bounds}")
    
    logger.info(f"Loading {len(tiles)} tiles for geometry with bounds {wgs84_bounds}")
    
    # Load tiles
    tile_data = []
    for row, col in tiles:
        try:
            data = _load_tile(row, col, year, resolution)
            if data is not None:
                tile_data.append(data)
        except Exception as e:
            logger.warning(f"Failed to load tile R{row}_C{col}: {e}")
    
    if not tile_data:
        raise RuntimeError(f"Failed to load any tiles for bounds {wgs84_bounds}")
    
    # Merge tiles
    merged = xr.merge(tile_data) if len(tile_data) > 1 else tile_data[0]
    
    # Clip to geometry
    clipped = _clip_to_geometry(merged, shapely_geom, input_crs)
    
    # Reproject to input CRS ONLY if different from WGS84
    if not _is_wgs84(input_crs):
        clipped = clipped.rio.reproject(input_crs)
    
    logger.info(f"Loaded population data: shape={clipped.shape}")
    return clipped


def _extract_geometry_and_crs(geometry, crs_param):
    """Extract shapely geometry and CRS using native library methods.
    
    Returns:
        tuple: (shapely_geometry, crs_string)
    """
    
    if isinstance(geometry, tuple):
        # Bounds tuple - CRS is REQUIRED
        if crs_param is None:
            raise ValueError("CRS parameter is required when using tuple bounds")
        
        minx, miny, maxx, maxy = geometry
        if len(geometry) != 4 or minx >= maxx or miny >= maxy:
            raise ValueError(f"Invalid bounds format: {geometry}")
        
        if box is None:
            raise ImportError("shapely is required for geometry handling. Install with: pip install shapely")
        
        shapely_geom = box(minx, miny, maxx, maxy)
        return shapely_geom, str(crs_param)
    
    elif hasattr(geometry, 'crs') and hasattr(geometry, 'geometry'):
        # GeoDataFrame - use native .crs property
        if gpd is None:
            raise ImportError("geopandas is required for GeoDataFrame input. Install with: pip install geopandas")
        
        if geometry.crs is None:
            raise ValueError("GeoDataFrame must have a CRS defined")
        
        # Get union of all geometries using geopandas method
        if len(geometry) == 1:
            shapely_geom = geometry.geometry.iloc[0]
        else:
            shapely_geom = geometry.union_all()
        
        # Use geopandas native CRS representation
        return shapely_geom, geometry.crs.to_string()
    
    elif hasattr(geometry, '__geo_interface__') or hasattr(geometry, 'geoms') or str(type(geometry)).startswith("<class 'shapely"):
        # Shapely geometry - use safer detection
        if shapely is None:
            raise ImportError("shapely is required for shapely geometry input. Install with: pip install shapely")
        
        if crs_param is None:
            raise ValueError("CRS parameter is required for Shapely geometries")
        
        return geometry, str(crs_param)
    
    elif isinstance(geometry, dict):
        # GeoJSON dict
        return _extract_from_geojson_dict(geometry)
    
    elif isinstance(geometry, str):
        # GeoJSON string or file path
        return _extract_from_geojson_string(geometry)
    
    else:
        raise ValueError(f"Unsupported geometry type: {type(geometry)}")


def _extract_from_geojson_dict(geojson_dict):
    """Extract geometry and CRS from GeoJSON dict using geopandas."""
    if gpd is None:
        raise ImportError("geopandas is required for GeoJSON input. Install with: pip install geopandas")
    
    # Let geopandas handle the GeoJSON parsing
    gdf = gpd.GeoDataFrame.from_features([geojson_dict])
    
    # Check if GeoJSON has CRS info that geopandas detected
    if gdf.crs is not None:
        return gdf.geometry.iloc[0], gdf.crs.to_string()
    
    # Check for CRS in original GeoJSON dict
    if 'crs' in geojson_dict:
        crs = geojson_dict['crs']
        gdf = gdf.set_crs(crs)
        return gdf.geometry.iloc[0], gdf.crs.to_string()
    
    raise ValueError("GeoJSON must include CRS information")


def _extract_from_geojson_string(geojson_input):
    """Extract geometry and CRS from GeoJSON string or file using geopandas."""
    if gpd is None:
        raise ImportError("geopandas is required for GeoJSON input. Install with: pip install geopandas")
    
    # File path - let geopandas handle it
    if geojson_input.endswith(('.geojson', '.json')):
        gdf = gpd.read_file(geojson_input)  # geopandas native file reading
        if gdf.crs is None:
            raise ValueError("GeoJSON file must have CRS information")
        return gdf.union_all(), gdf.crs.to_string()
    
    # JSON string - parse and use geopandas
    try:
        if json is None:
            raise ImportError("json module is required for GeoJSON string parsing")
        geojson_dict = json.loads(geojson_input)
        return _extract_from_geojson_dict(geojson_dict)
    except Exception as e:
        if json and hasattr(json, 'JSONDecodeError') and isinstance(e, json.JSONDecodeError):
            raise ValueError(f"Invalid GeoJSON string: {e}")
        else:
            raise


def _is_wgs84(crs):
    """Check if CRS is WGS84 using geopandas CRS comparison."""
    try:
        if CRS is not None:
            # Use pyproj's native comparison
            input_crs_obj = CRS.from_user_input(crs)
            wgs84_crs_obj = CRS.from_epsg(4326)
            return input_crs_obj.equals(wgs84_crs_obj)
    except:
        pass
    
    # Fallback to string comparison
    crs_str = str(crs).upper()
    return any(wgs84_id in crs_str for wgs84_id in ['EPSG:4326', 'WGS84', 'WGS 84'])


def _get_wgs84_bounds(shapely_geom, input_crs):
    """Get WGS84 bounds from geometry - transform only if needed.
    
    Returns:
        tuple: (minx, miny, maxx, maxy) in WGS84
    """
    # Check if already in WGS84 - no transformation needed
    if _is_wgs84(input_crs):
        return shapely_geom.bounds
    
    # Transform to WGS84 using geopandas native methods
    if gpd is None:
        raise ImportError("geopandas is required for CRS transformation. Install with: pip install geopandas")
    
    gdf = gpd.GeoDataFrame([1], geometry=[shapely_geom], crs=input_crs)
    gdf_wgs84 = gdf.to_crs("EPSG:4326")  # geopandas native transformation
    
    return gdf_wgs84.geometry.iloc[0].bounds


def _clip_to_geometry(data_array, shapely_geom, input_crs):
    """Clip raster data to geometry - transform only if needed."""
    
    # If input is already WGS84, use geometry directly
    if _is_wgs84(input_crs):
        clip_geom = shapely_geom
    else:
        # Transform geometry to WGS84 for clipping (data is in WGS84)
        if gpd is None:
            raise ImportError("geopandas is required for CRS transformation. Install with: pip install geopandas")
        
        gdf = gpd.GeoDataFrame([1], geometry=[shapely_geom], crs=input_crs)
        clip_geom = gdf.to_crs("EPSG:4326").geometry.iloc[0]  # native geopandas
    
    # Simple bounds clipping for now (can enhance later with rasterio.mask)
    minx, miny, maxx, maxy = clip_geom.bounds
    return data_array.sel(x=slice(minx, maxx), y=slice(maxy, miny))


def _generate_cache_key(geometry, crs, year, resolution):
    """Generate cache key for different geometry types."""
    
    if isinstance(geometry, tuple):
        # Simple bounds
        geom_key = f"bounds_{geometry}"
    else:
        # Hash the WKT representation
        import hashlib
        if hasattr(geometry, 'geometry'):  # GeoDataFrame
            wkt = geometry.union_all().wkt
        else:  # Shapely
            wkt = geometry.wkt
        
        geom_hash = hashlib.md5(wkt.encode()).hexdigest()[:16]
        geom_key = f"geom_{geom_hash}"
    
    return cache_key(
        geometry=geom_key,
        crs=str(crs),
        year=year,
        resolution=resolution
    )


def _calculate_tiles(bounds: Tuple[float, float, float, float]) -> List[Tuple[int, int]]:
    """Calculate required tiles for bounds."""
    minx, miny, maxx, maxy = bounds
    rows, cols = GRID_SIZE['rows'], GRID_SIZE['cols']
    tile_width, tile_height = 360 / cols, 180 / rows  # 10° each
    
    # Calculate tile indices (1-based)
    min_col = max(1, min(cols, int((minx + 180) / tile_width) + 1))
    max_col = max(1, min(cols, int((maxx + 180) / tile_width) + 1))
    min_row = max(1, min(rows, int((90 - maxy) / tile_height) + 1))
    max_row = max(1, min(rows, int((90 - miny) / tile_height) + 1))
    
    return [(row, col) for row in range(min_row, max_row + 1) 
                       for col in range(min_col, max_col + 1)]


def _load_tile(row: int, col: int, year: int, resolution: str) -> Optional[DataArray]:
    """Load single tile using VSI protocol."""
    filename = f"GHS_POP_E{year}_GLOBE_R2023A_4326_{resolution}_V1_0_R{row}_C{col}"
    zip_url = f"{GHS_BASE_URL}/GHS_POP_E{year}_GLOBE_R2023A_4326_{resolution}/V1-0/tiles/{filename}.zip"
    vsi_path = f"/vsizip/vsicurl/{zip_url}/{filename}.tif"
    
    try:
        data = rioxarray.open_rasterio(vsi_path).load()
        # Remove band dimension if single band
        if 'band' in data.dims and data.sizes['band'] == 1:
            data = data.squeeze('band', drop=True)
        return data
    except Exception as e:
        logger.error(f"Failed to load tile R{row}_C{col}: {e}")
        raise RuntimeError(f"Failed to load tile R{row}_C{col}") from e


# Cache management functions
def clear_population_cache() -> dict:
    """Clear population data cache."""
    from ghsci.caching import clear_cache
    return clear_cache("*")

def reset_population_cache() -> dict:
    """Reset entire population cache."""
    from ghsci.caching import reset_cache
    return reset_cache()

def population_cache_info() -> dict:
    """Get population cache information."""
    from ghsci.caching import cache_info
    return cache_info()


def load_population_density_local(
    filename: str,
    *,
    bands: Optional[List[int]] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **kwargs
) -> DataArray:
    """
    Load population density data from a local raster file.
    
    This function loads raster files from the configured population density directory
    using the loaders.load_raster function. The directory is specified by the
    population_density_dir configuration variable.
    
    Parameters
    ----------
    filename : str
        Name of the raster file (relative to population_density_dir).
    bands : Optional[List[int]], optional
        List of band numbers to load. If None, all bands are loaded.
    bounds : Optional[Tuple[float, float, float, float]], optional
        Spatial bounds to clip the data (minx, miny, maxx, maxy).
    crs : Optional[Union[str, int]], optional
        Target CRS for the data. If provided, data will be reprojected.
    **kwargs
        Additional keyword arguments passed to rioxarray.open_rasterio.
    
    Returns
    -------
    xr.DataArray
        Population density raster data.
    
    Examples
    --------
    >>> # Load a local population density raster
    >>> data = load_population_density_local("italy_population_2025.tif")
    >>> 
    >>> # Load with spatial filtering
    >>> bounds = (12.4, 41.8, 12.6, 42.0)  # Rome area
    >>> data = load_population_density_local("italy_population_2025.tif", bounds=bounds)
    >>> 
    >>> # Load specific band
    >>> data = load_population_density_local("multi_band_pop.tif", bands=[1])
    """
    try:
        from ghsci.settings import config
    except ImportError as e:
        raise ImportError("Configuration system not available. Cannot access population_density_dir.") from e
    
    # Construct full path relative to population_density_dir
    population_dir = config.population_density_dir
    file_path = population_dir / filename
    
    if not file_path.exists():
        raise FileNotFoundError(f"Population density file not found: {file_path}")
    
    logger.info(f"Loading population density from: {file_path}")
    
    try:
        return load_raster(
            str(file_path),
            bands=bands,
            bounds=bounds,
            crs=crs,
            **kwargs
        )
    except Exception as e:
        logger.error(f"Failed to load population density from {file_path}: {e}")
        raise


def load_population_density(
    *,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **kwargs
) -> DataArray:
    """
    Load population density data using the default configured filename.
    
    This is a convenience function that uses the population_density_url
    configuration variable to load the default population density raster file.
    
    Parameters
    ----------
    bounds : Optional[Tuple[float, float, float, float]], optional
        Spatial bounds to clip the data (minx, miny, maxx, maxy).
    crs : Optional[Union[str, int]], optional
        Target CRS for the data. If provided, data will be reprojected.
    **kwargs
        Additional keyword arguments passed to load_population_density_local.
    
    Returns
    -------
    xr.DataArray
        Population density raster data.
    
    Examples
    --------
    >>> # Load default population density file
    >>> data = load_population_density()
    >>> 
    >>> # Load with spatial filtering
    >>> bounds = (12.4, 41.8, 12.6, 42.0)  # Rome area
    >>> data = load_population_density(bounds=bounds)
    """
    try:
        from ghsci.settings import config
    except ImportError as e:
        raise ImportError("Configuration system not available. Cannot access population_density_url.") from e
    
    filename = config.population_density_url
    logger.info(f"Loading default population density file: {filename}")
    
    return load_population_density_local(
        filename,
        bounds=bounds,
        crs=crs,
        **kwargs
    )


