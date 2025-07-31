import logging
import json
import numpy as np
from typing import Any, Dict, List, Optional, Protocol, Union, Tuple

import pandas as pd
import geopandas as gpd
import rasterio
from rasterio.windows import from_bounds
from fiona.errors import FionaError

# Optional dependencies
try:
    import quackosm as qosm
except ImportError:
    qosm = None

try:
    import osmnx as ox
except ImportError:
    ox = None

# Configure module logger
logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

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
    reader_kwargs = kwargs.copy()
    if engine:
        reader_kwargs['engine'] = engine
    return _load_geopandas_format(path, gpd.read_parquet, bounds=bounds, crs=crs, **reader_kwargs)

# PBF loader using QuackOSM
def load_pbf(
    path: str,
    *,
    tags: Optional[Dict[str, Union[str, List[str]]]] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
    quackosm_kwargs: Optional[Dict[str, Any]] = None,
) -> gpd.GeoDataFrame:
    if not qosm:
        raise ImportError("quackosm is required for PBF loading")
    params = quackosm_kwargs.copy() if quackosm_kwargs else {}
    params.setdefault('sort_result', False)
    params.setdefault('ignore_cache', True)
    params.setdefault('keep_all_tags', True)
    if tags:
        params['tags_filter'] = tags
        params.setdefault('explode_tags', False)
    if bounds:
        params['geometry_filter'] = bounds
    gdf = qosm.convert_pbf_to_geodataframe(path, **params)
    if crs:
        # Only transform if current CRS is different from target
        current_crs = getattr(gdf, 'crs', None)
        if current_crs is not None and str(current_crs) != str(crs):
            gdf = gdf.to_crs(crs)
    return gdf

# Raster loader returning xarray.DataArray
import xarray as xr
from rasterio.warp import calculate_default_transform, reproject, Resampling


def load_raster(
    path: str,
    *,
    bands: Optional[List[int]] = None,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    crs: Optional[Union[str, int]] = None,
) -> xr.DataArray:
    with rasterio.open(path) as src:
        target_bands = bands or src.indexes
        if bounds:
            window = from_bounds(*bounds, src.transform)
            out_transform = src.window_transform(window)
        else:
            window = None
            out_transform = src.transform

        if crs and src.crs != crs:
            dst_transform, width, height = calculate_default_transform(
                src.crs, crs, src.width, src.height, *src.bounds
            )
            data = np.zeros((len(target_bands), height, width), dtype=src.dtypes[0])
            for i, b in enumerate(target_bands):
                reproject(
                    source=rasterio.band(src, b),
                    destination=data[i],
                    src_transform=src.transform,
                    src_crs=src.crs,
                    dst_transform=dst_transform,
                    dst_crs=crs,
                    resampling=Resampling.nearest,
                )
            transform = dst_transform
        else:
            arrs = [src.read(b, window=window) for b in target_bands]
            data = np.stack(arrs)
            transform = out_transform

        y = np.arange(data.shape[1])
        x = np.arange(data.shape[2])
        da = xr.DataArray(
            data,
            coords={'band': target_bands, 'y': y, 'x': x},
            dims=['band', 'y', 'x'],
            attrs={'transform': transform, 'crs': crs or src.crs},
        )
        return da

# Tabular data loaders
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
    **kwargs: Any,
) -> Any:
    if not ox:
        raise ImportError("OSMnx is required for graph loading")
    G = ox.graph_from_place(place, network_type=network_type, **kwargs)
    if bounds:
        G = ox.truncate.truncate_graph_bbox(G, *bounds)
    if crs:
        G = ox.project_graph(G, to_crs=crs)
    return G


def load_osmnx_features(
    place: Optional[str] = None,
    *,
    bounds: Optional[Tuple[float, float, float, float]] = None,
    tags: Dict[str, Union[str, bool]] = None,
    crs: Optional[Union[str, int]] = None,
    **kwargs: Any,
) -> gpd.GeoDataFrame:
    if not ox:
        raise ImportError("OSMnx is required for features loading")

    try:
        if bounds is not None:
            # OSMnx expects north, south, east, west order (lat/lat/lon/lon)
            left, bottom, right, top = bounds
            gdf = ox.features_from_bbox((left, bottom, right, top), tags=tags or {}, **kwargs)
        elif place:
            gdf = ox.features_from_place(place, tags=tags or {}, **kwargs)
        else:
            raise ValueError("Either 'place' or 'bounds' must be provided")
        
        return _postprocess_gdf(gdf, bounds, crs)
    except Exception as e:
        # Check if it's an OSMnx InsufficientResponseError or similar
        if "InsufficientResponseError" in str(type(e).__name__) or "No matching features" in str(e):
            import geopandas as gpd
            return gpd.GeoDataFrame(columns=['geometry'])
        else:
            raise  # Re-raise other exceptions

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
