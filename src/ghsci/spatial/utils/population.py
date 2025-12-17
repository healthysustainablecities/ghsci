"""Population raster data loading for GHS-POP datasets."""

import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional, Tuple, Union

import geopandas as gpd
import shapely
import xarray as xr
from pyproj import CRS

# Configure GDAL for HTTP/VSI access (required for vsicurl protocol)
os.environ.setdefault("GDAL_DISABLE_READDIR_ON_OPEN", "YES")
os.environ.setdefault("GDAL_HTTP_MULTIPLEX", "YES")
os.environ.setdefault("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif,.tiff,.zip")

if TYPE_CHECKING:
    from ghsci.spatial.region import Region

from ghsci.cache import build_key
from ghsci.cache.artifacts import load_raster_from_cog, save_raster_to_cog
from ghsci.cache.codecs import RasterCogCodec
from ghsci.cache.unified import get_namespace_cache
from ghsci.settings.core_config import CoreConfig
from ghsci.spatial.datasources.loaders import load_raster
from ghsci.spatial.layers.metadata import attach_layer_metadata
from ghsci.spatial.utils.geometry import normalize_geometry_input

logger = logging.getLogger(__name__)

# Public API
__all__ = ["fetch_ghs_pop", "load_population_density"]

# GHS-POP configuration constants
VALID_YEARS = [1975, 1980, 1985, 1990, 1995, 2000, 2005, 2010, 2015, 2020]
VALID_RESOLUTIONS = ["3ss", "30ss"]
GHS_BASE_URL = (
    "https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/GHS_POP_GLOBE_R2023A"
)
GRID_SIZE = {"rows": 18, "cols": 36}  # Standard GHS 10° x 10° grid
MAX_WORKERS = 8
WGS84_BOUNDS = (-180, -90, 180, 90)  # (minx, miny, maxx, maxy)
GHS_TILE_SIZE_DEGREES = 10  # Each tile is 10° x 10°
EPSG_WGS84 = "EPSG:4326"


# Custom exceptions
class PopulationDataError(Exception):
    """Base exception for population data operations."""

    pass


class TileDownloadError(PopulationDataError):
    """Raised when tile download fails."""

    pass


class TileMergeError(PopulationDataError):
    """Raised when tile merging fails."""

    pass


@dataclass(frozen=True)
class TileCoordinate:
    """Represents a tile coordinate in the GHS grid."""

    row: int
    col: int

    def __str__(self) -> str:
        return f"R{self.row}_C{self.col}"


def fetch_ghs_pop(
    geometry: Optional[Union[str, Path, shapely.Geometry, gpd.GeoDataFrame]] = None,
    region: Optional["Region"] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    place: Optional[str] = None,
    crs: Optional[Union[str, CRS]] = None,
    *,
    year: int = 2020,
    resolution: str = "3ss",
    use_cache: bool = True,
    cache_expiry_days: Optional[int] = None,
    force_refresh: bool = False,
) -> xr.DataArray:
    """Load GHS-POP data for specified geometry.

    Args:
        geometry: Boundary geometry (shapely, geodataframe, geojson)
        region: Region object (preferred for analysis workflows)
        bounds: Bounding box (minx, miny, maxx, maxy) - alternative to geometry
        place: Place name (e.g., "Turin, Italy") - uses OSMnx geocoding
        crs: CRS specification - REQUIRED for bounds, optional for others
        year: Population data year (1975-2030, 5-year intervals)
        resolution: "3ss" (100m) or "30ss" (1km)
        use_cache: Enable caching (default: True)
        cache_expiry_days: Cache expiration in days (default: 30)
        force_refresh: Force fresh download, skip cache (default: False)

    Returns:
        xarray.DataArray with population data in same CRS as input geometry

    Examples:
        >>> data = fetch_ghs_pop(bounds=(12.4, 41.8, 12.6, 42.0), crs="EPSG:4326")
        >>> data = fetch_ghs_pop(region=my_region, year=2020)
        >>> data = fetch_ghs_pop(place="Turin, Italy", year=2020)
        >>> data = fetch_ghs_pop(geometry=shapely_polygon, resolution="30ss")
    """
    logger.info(f"Fetching GHS-POP data: year={year}, resolution={resolution}")

    geom, geom_crs = normalize_geometry_input(
        geometry=geometry, place=place, region=region, bounds=bounds, crs=crs
    )
    logger.debug(f"Input geometry normalized to CRS: {geom_crs}")

    if not use_cache:
        logger.info("Cache disabled, loading data directly")
        return _load_population_data(geom, geom_crs, year, resolution)

    logger.debug("Checking cache for existing data")
    params = {
        "geometry_wkt": geom.wkt,
        "crs": str(geom_crs),
        "year": year,
        "resolution": resolution,
    }
    cache_key = build_key(domain="population", params=params, version="1")
    logger.debug(f"Cache key generated: {cache_key[:50]}...")

    cache = get_namespace_cache("population")
    codec = RasterCogCodec(filename="data.cog.tif", compression="lzw")

    def _load() -> xr.DataArray:
        return _load_population_data(geom, geom_crs, year, resolution)

    return cache.get_or_set(
        cache_key,
        _load,
        codec=codec,
        mem=False,  # avoid caching potentially large rasters in-process
        disk=True,
        ttl=None,
        lock_timeout=300.0,
        force=force_refresh,
    )


def _load_population_data(
    geometry: shapely.Geometry, crs: Union[str, CRS], year: int, resolution: str
) -> xr.DataArray:
    """Load population data without caching (internal function)."""
    logger.debug(f"Loading population data: year={year}, resolution={resolution}")
    _validate_inputs(year, resolution)

    # Get WGS84 bounds for GHS-POP download
    logger.debug("Calculating WGS84 bounds for tile selection")
    wgs84_bounds = _get_wgs84_bounds(geometry, crs)
    _validate_bounds(wgs84_bounds)
    logger.debug(f"WGS84 bounds: {wgs84_bounds}")

    # Calculate and load required tiles
    logger.debug("Calculating required tiles")
    tiles = _calculate_tiles(wgs84_bounds)
    if not tiles:
        raise ValueError(f"No tiles found for bounds {wgs84_bounds}")

    logger.info(f"Loading {len(tiles)} tiles for geometry with bounds {wgs84_bounds}")
    tile_data = _download_tiles_parallel(tiles, year, resolution)
    logger.debug(f"Successfully downloaded {len(tile_data)} tiles")

    # Merge tiles and process
    logger.debug("Merging downloaded tiles")
    merged = _merge_tiles(tile_data)
    logger.debug(f"Merged data shape: {merged.shape}")

    logger.debug("Clipping data to input geometry")
    clipped = _clip_to_geometry(merged, geometry, crs)
    logger.debug(f"Clipped data shape: {clipped.shape}")

    # Reproject if needed
    if not _is_wgs84(crs):
        logger.info(f"Reprojecting data from WGS84 to {crs}")
        clipped = _reproject_data(clipped, crs)
        logger.debug(f"Reprojected data shape: {clipped.shape}")
    else:
        logger.debug("No reprojection needed - input is already WGS84")

    # Add metadata
    logger.debug("Adding metadata to dataset")
    try:
        attach_layer_metadata(
            clipped,
            {
                "source": "GHS-POP",
                "source_url": GHS_BASE_URL,
                "parameters": {
                    "year": year,
                    "resolution": resolution,
                    "bounds": wgs84_bounds,
                },
                "crs": crs,
            },
        )
    except Exception:
        # Fallback to legacy metadata adder (best effort)
        _add_metadata(clipped, year, resolution, crs)

    logger.info(
        f"Population data loading complete: shape={clipped.shape}, CRS={clipped.rio.crs}"
    )
    return clipped


def _validate_inputs(year: int, resolution: str) -> None:
    """Validate input parameters."""
    if year not in VALID_YEARS:
        raise ValueError(f"Year must be one of {VALID_YEARS}, got {year}")
    if resolution not in VALID_RESOLUTIONS:
        raise ValueError(
            f"Resolution must be one of {VALID_RESOLUTIONS}, got {resolution}"
        )


def _validate_bounds(bounds: Tuple[float, float, float, float]) -> None:
    """Validate WGS84 bounds."""
    minx, miny, maxx, maxy = bounds
    minx_valid, miny_valid, maxx_valid, maxy_valid = WGS84_BOUNDS

    if not (
        minx_valid <= minx <= maxx_valid
        and minx_valid <= maxx <= maxx_valid
        and miny_valid <= miny <= maxy_valid
        and miny_valid <= maxy <= maxy_valid
    ):
        raise ValueError(f"Geometry bounds outside valid range: {bounds}")


def _download_tiles_parallel(
    tiles: List[TileCoordinate], year: int, resolution: str
) -> List[xr.DataArray]:
    """Download tiles in parallel using ThreadPoolExecutor."""
    logger.info(
        f"Downloading {len(tiles)} tiles in parallel (max {MAX_WORKERS} workers)"
    )
    tile_data = []
    failed_tiles = []

    max_workers = min(MAX_WORKERS, len(tiles)) if tiles else 1
    logger.debug(f"Using {max_workers} worker threads")

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        logger.debug("Submitting tile download tasks")
        future_to_tile = {
            executor.submit(_load_tile, tile.row, tile.col, year, resolution): tile
            for tile in tiles
        }

        logger.debug("Processing completed tile downloads")
        completed = 0
        for future in as_completed(future_to_tile):
            completed += 1
            tile = future_to_tile[future]

            # Log progress every 5 tiles or at completion
            if completed % 5 == 0 or completed == len(tiles):
                logger.info(f"Downloaded {completed}/{len(tiles)} tiles")

            try:
                data = future.result()
                if data is not None:
                    tile_data.append(data)
                    logger.debug(f"Successfully loaded tile {tile}")
                else:
                    logger.warning(f"Tile {tile} returned None data")
            except (RuntimeError, OSError, ValueError) as e:
                failed_tiles.append(str(tile))
                error_details = f"{type(e).__name__}: {str(e)}"
                if e.__cause__:
                    error_details += f" (caused by: {type(e.__cause__).__name__}: {str(e.__cause__)})"
                logger.error(f"Failed to load tile {tile}: {error_details}")
                logger.error(f"Tile error details: {type(e).__name__}: {str(e)}")
                # Store exception details for inclusion in final error message
                if not hasattr(_download_tiles_parallel, "_tile_errors"):
                    _download_tiles_parallel._tile_errors = {}
                _download_tiles_parallel._tile_errors[str(tile)] = error_details

    logger.info(f"Successfully downloaded {len(tile_data)}/{len(tiles)} tiles")

    if not tile_data:
        error_msg = f"Failed to load any tiles (year={year}, resolution={resolution})"
        if failed_tiles:
            error_msg += f". Failed tiles: {', '.join(failed_tiles)}"
            # Include actual exception details if available
            if hasattr(_download_tiles_parallel, "_tile_errors"):
                error_details = []
                for tile_name in failed_tiles:
                    if tile_name in _download_tiles_parallel._tile_errors:
                        error_details.append(
                            f"{tile_name}: {_download_tiles_parallel._tile_errors[tile_name]}"
                        )
                if error_details:
                    error_msg += f". Error details: {'; '.join(error_details)}"
                # Clean up
                delattr(_download_tiles_parallel, "_tile_errors")
        logger.error(error_msg)
        raise TileDownloadError(error_msg)

    if failed_tiles:
        logger.warning(f"Some tiles failed to load: {failed_tiles}")

    return tile_data


def _merge_tiles(tile_data: List[xr.DataArray]) -> xr.DataArray:
    """Merge multiple tiles into a single dataset."""
    logger.debug(f"Merging {len(tile_data)} tiles")

    if len(tile_data) == 1:
        logger.debug("Single tile - no merging needed")
        return tile_data[0]

    try:
        logger.debug("Using rioxarray merge_arrays for optimal merging")
        from rioxarray.merge import merge_arrays

        merged = merge_arrays(tile_data)
        logger.debug(f"Merge complete using rioxarray: shape={merged.shape}")
        return merged
    except ImportError:
        logger.warning("rioxarray not available for merging; using xarray fallback")
        merged = xr.combine_by_coords(tile_data)
        logger.debug(f"Merge complete using xarray fallback: shape={merged.shape}")
        return merged


def _reproject_data(data: xr.DataArray, target_crs: Union[str, CRS]) -> xr.DataArray:
    """Reproject data to target CRS."""
    logger.debug(f"Reprojecting data from {data.rio.crs} to {target_crs}")
    try:
        reprojected = data.rio.reproject(target_crs)
        logger.debug(
            f"Reprojection successful: {data.rio.crs} -> {reprojected.rio.crs}"
        )
        return reprojected
    except Exception as e:
        logger.error(f"Reprojection failed: {data.rio.crs} -> {target_crs}: {e}")
        raise RuntimeError(f"Failed to reproject to {target_crs}: {e}") from e


def _add_metadata(
    data: xr.DataArray, year: int, resolution: str, crs: Union[str, CRS]
) -> None:
    """Add metadata attributes to the dataset."""
    logger.debug(
        f"Adding metadata: source=GHS_POP_GLOBE_R2023A, year={year}, resolution={resolution}"
    )
    try:
        data.name = getattr(data, "name", None) or "population"
        data.assign_attrs(
            {
                "source": "GHS_POP_GLOBE_R2023A",
                "year": year,
                "resolution": resolution,
                "ghs_base_url": GHS_BASE_URL,
                "input_crs": str(crs),
            }
        )
        logger.debug("Metadata added successfully")
    except Exception as e:
        logger.warning(f"Failed to add metadata (non-fatal): {e}")
        # Non-fatal if attrs setting fails
        pass


def _is_wgs84(crs: Union[str, CRS]) -> bool:
    """Check if CRS is WGS84 using pyproj CRS comparison."""
    try:
        input_crs_obj = CRS.from_user_input(crs)
        wgs84_crs_obj = CRS.from_epsg(4326)
        return input_crs_obj.equals(wgs84_crs_obj)
    except Exception as e:
        logger.warning(f"CRS comparison failed, using string fallback: {e}")
        # Fallback to string comparison
        crs_str = str(crs).upper()
        return any(wgs84_id in crs_str for wgs84_id in ["EPSG:4326", "WGS84", "WGS 84"])


def _get_wgs84_bounds(
    shapely_geom: shapely.Geometry, input_crs: Union[str, CRS]
) -> Tuple[float, float, float, float]:
    """Get WGS84 bounds from geometry - transform only if needed."""
    logger.debug(f"Getting WGS84 bounds for geometry with CRS: {input_crs}")

    if _is_wgs84(input_crs):
        logger.debug("Input CRS is already WGS84, using bounds directly")
        bounds = shapely_geom.bounds
        logger.debug(f"WGS84 bounds: {bounds}")
        return bounds

    # Transform to WGS84 using geopandas
    logger.debug(f"Transforming geometry from {input_crs} to WGS84")
    try:
        gdf = gpd.GeoDataFrame([1], geometry=[shapely_geom], crs=input_crs)
        gdf_wgs84 = gdf.to_crs(EPSG_WGS84)
        bounds = gdf_wgs84.geometry.iloc[0].bounds
        logger.debug(f"Transformed to WGS84 bounds: {bounds}")
        return bounds
    except Exception as e:
        logger.error(f"Failed to transform geometry to WGS84: {e}")
        raise RuntimeError(f"Failed to transform geometry to WGS84: {e}") from e


def _clip_to_geometry(
    data_array: xr.DataArray, shapely_geom: shapely.Geometry, input_crs: Union[str, CRS]
) -> xr.DataArray:
    """Clip raster data to geometry."""
    logger.debug(f"Clipping data to geometry with CRS: {input_crs}")
    logger.debug(f"Input data shape: {data_array.shape}")

    if _is_wgs84(input_crs):
        logger.debug("Using input geometry directly for clipping (already WGS84)")
        clip_geom = shapely_geom
    else:
        # Transform geometry to WGS84 for clipping
        logger.debug(f"Transforming geometry from {input_crs} to WGS84 for clipping")
        try:
            gdf = gpd.GeoDataFrame([1], geometry=[shapely_geom], crs=input_crs)
            clip_geom = gdf.to_crs(EPSG_WGS84).geometry.iloc[0]
            logger.debug("Geometry transformed successfully for clipping")
        except Exception as e:
            logger.error(f"Failed to transform geometry for clipping: {e}")
            raise RuntimeError(f"Failed to transform geometry for clipping: {e}") from e

    # Simple bounds clipping
    minx, miny, maxx, maxy = clip_geom.bounds
    logger.debug(
        f"Clipping to bounds: x={minx:.4f} to {maxx:.4f}, y={miny:.4f} to {maxy:.4f}"
    )

    clipped = data_array.sel(x=slice(minx, maxx), y=slice(maxy, miny))
    logger.debug(f"Clipped data shape: {clipped.shape}")
    return clipped


def _calculate_tiles(bounds: Tuple[float, float, float, float]) -> List[TileCoordinate]:
    """Calculate required tiles for bounds."""
    logger.debug(f"Calculating tiles for bounds: {bounds}")
    minx, miny, maxx, maxy = bounds
    rows, cols = GRID_SIZE["rows"], GRID_SIZE["cols"]

    # Calculate tile indices (1-based)
    min_col = max(1, min(cols, int((minx + 180) / GHS_TILE_SIZE_DEGREES) + 1))
    max_col = max(1, min(cols, int((maxx + 180) / GHS_TILE_SIZE_DEGREES) + 1))
    min_row = max(1, min(rows, int((90 - maxy) / GHS_TILE_SIZE_DEGREES) + 1))
    max_row = max(1, min(rows, int((90 - miny) / GHS_TILE_SIZE_DEGREES) + 1))

    tiles = [
        TileCoordinate(row, col)
        for row in range(min_row, max_row + 1)
        for col in range(min_col, max_col + 1)
    ]

    logger.debug(
        f"Calculated {len(tiles)} tiles: rows {min_row}-{max_row}, cols {min_col}-{max_col}"
    )
    return tiles


def _load_tile(
    row: int, col: int, year: int, resolution: str
) -> Optional[xr.DataArray]:
    """Load single tile using VSI protocol."""
    logger.info(f"Loading tile R{row}_C{col} for year {year}, resolution {resolution}")

    filename = f"GHS_POP_E{year}_GLOBE_R2023A_4326_{resolution}_V1_0_R{row}_C{col}"
    zip_url = f"{GHS_BASE_URL}/GHS_POP_E{year}_GLOBE_R2023A_4326_{resolution}/V1-0/tiles/{filename}.zip"
    vsi_path = f"/vsizip/vsicurl/{zip_url}/{filename}.tif"

    logger.info(f"Tile URL: {zip_url}")

    try:
        import rioxarray

        logger.info(f"Opening tile with rioxarray: {vsi_path}")
        data = rioxarray.open_rasterio(vsi_path).load()
        logger.info(f"Tile loaded successfully: shape={data.shape}")

        # Remove band dimension if single band
        if "band" in data.dims and data.sizes["band"] == 1:
            logger.debug("Removing single band dimension")
            data = data.squeeze("band", drop=True)
            logger.debug(f"After band removal: shape={data.shape}")

        logger.debug(f"Tile R{row}_C{col} ready: shape={data.shape}")
        return data

    except OSError as e:
        logger.error(f"Failed to access tile R{row}_C{col}: {e}")
        raise RuntimeError(f"Failed to access tile R{row}_C{col}: {e}") from e
    except ValueError as e:
        logger.error(f"Invalid data format in tile R{row}_C{col}: {e}")
        raise RuntimeError(f"Invalid data format in tile R{row}_C{col}: {e}") from e
    except Exception as e:
        logger.error(f"Unexpected error loading tile R{row}_C{col}: {e}")
        raise RuntimeError(f"Unexpected error loading tile R{row}_C{col}: {e}") from e


def load_population_density(
    filename: Optional[str] = None,
    *,
    bands: Optional[List[int]] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    **kwargs,
) -> xr.DataArray:
    """Load population density data from a raster file.

    Args:
        filename: Raster file name (relative to population_dir).
                 If None, uses default from config.
        bands: Band numbers to load (None = all bands)
        bounds: Spatial bounds (minx, miny, maxx, maxy) for clipping
        crs: Target CRS for reprojection
        **kwargs: Additional arguments for rioxarray.open_rasterio

    Returns:
        xarray.DataArray with population density data

    Examples:
        >>> data = load_population_density()  # Load default file
        >>> data = load_population_density("italy_pop.tif")  # Load specific file
        >>> data = load_population_density("italy_pop.tif", bounds=(12.4, 41.8, 12.6, 42.0))
    """
    # Use default filename if none provided.
    # IMPORTANT: avoid reading user config here; execution should be driven by explicit inputs.
    if filename is None:
        filename = "population.tif"
        logger.info(f"Using default population density file name: {filename}")
    else:
        logger.info(f"Loading population density file: {filename}")

    # Construct full path relative to core population_dir
    population_dir = CoreConfig().population_dir
    file_path = population_dir / filename

    if not file_path.exists():
        raise FileNotFoundError(f"Population density file not found: {file_path}")

    logger.info(f"Loading population density from: {file_path}")

    try:
        return load_raster(
            str(file_path), bands=bands, bounds=bounds, crs=crs, **kwargs
        )
    except Exception as e:
        raise RuntimeError(f"Failed to load raster from {file_path}: {e}")
