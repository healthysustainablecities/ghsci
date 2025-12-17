from __future__ import annotations

import logging
from typing import Any, Literal, Tuple

try:
    import geopandas as gpd  # type: ignore
except Exception:  # pragma: no cover
    gpd = None  # type: ignore

try:
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover
    np = None  # type: ignore

try:
    import xarray as xr  # type: ignore
except Exception:  # pragma: no cover
    xr = None  # type: ignore

try:
    import networkx as nx  # type: ignore
except Exception:  # pragma: no cover
    nx = None  # type: ignore

from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

logger = logging.getLogger(__name__)


def _bounds_of(geom: BaseGeometry) -> Tuple[float, float, float, float]:
    minx, miny, maxx, maxy = geom.bounds
    return float(minx), float(miny), float(maxx), float(maxy)


def crop_layer_to_boundary(
    obj: Any,
    boundary_geom: BaseGeometry,
    boundary_crs: str,
    *,
    mode: Literal["auto", "bbox", "exact"] = "auto",
    strict: bool = False,
) -> Any:
    """Crop a spatial object to the provided boundary.

    - Vector (GeoPandas): bbox prefilter via sindex, then geopandas.clip for exact.
    - Raster (xarray/rioxarray): clip_box by default; exact mask via rio.clip when mode='exact'.
    - NetworkX: keep nodes inside bbox; drop edges referencing removed nodes.
    - Generic: no-op with warning.
    """
    if boundary_geom is None:
        return obj

    # If strict is not explicitly requested by caller, use global default from settings
    try:
        if not strict:
            from ghsci.settings import (
                settings as _settings,  # lazy import to avoid cycles
            )

            strict = bool(getattr(_settings.core, "strict_cropping", True))
    except Exception:
        # Default to strict if settings are not available
        strict = strict or True

    bbox_tuple = _bounds_of(boundary_geom)

    # GeoPandas
    if gpd is not None and isinstance(obj, gpd.GeoDataFrame):
        try:
            # Fast bbox prefilter
            if len(obj) > 0 and getattr(obj, "sindex", None) is not None:
                envelope = box(*bbox_tuple)
                idx = list(obj.sindex.intersection(envelope.bounds))  # type: ignore[attr-defined]
                obj = obj.iloc[idx] if idx else obj.iloc[0:0]
            # Exact clip
            if len(obj) > 0:
                obj = gpd.clip(obj, boundary_geom)
        except Exception as e:
            logger.warning(f"Vector crop failed: {e}")
        if strict and len(obj) == 0:
            raise ValueError(
                f"Vector layer is empty after cropping to region boundary. "
                f"This usually means the data covers a different geographic area than the region. "
                f"Region bounds (minx, miny, maxx, maxy): {bbox_tuple}. "
                f"Please verify that your data files match the region location."
            )
        return obj

    # xarray / rioxarray
    if xr is not None and isinstance(obj, xr.DataArray) and hasattr(obj, "rio"):
        try:
            minx, miny, maxx, maxy = bbox_tuple
            if mode in ("auto", "bbox"):
                try:
                    obj = obj.rio.clip_box(minx=minx, miny=miny, maxx=maxx, maxy=maxy)
                except Exception:
                    # Fallback to coordinate slice
                    obj = obj.sel(x=slice(minx, maxx), y=slice(miny, maxy))
            else:  # exact
                from shapely.geometry import mapping

                obj = obj.rio.clip([mapping(boundary_geom)], boundary_crs, drop=True)
        except Exception as e:
            logger.warning(f"Raster crop failed: {e}")
        if strict:
            x_size = obj.sizes.get("x", 0)
            y_size = obj.sizes.get("y", 0)

            # Check for empty dimensions
            if x_size == 0 or y_size == 0:
                error_type = "empty"
            # Check for all-NaN data (has dimensions but no valid data)
            elif x_size > 0 and y_size > 0 and np is not None:
                data = obj.values
                if data.size > 0 and np.all(np.isnan(data)):
                    error_type = "all NaN values"
                else:
                    error_type = None
            else:
                error_type = None

            if error_type:
                raise ValueError(
                    f"Raster layer is {error_type} after cropping to region boundary. "
                    f"This usually means the data covers a different geographic area than the region. "
                    f"Region bounds (minx, miny, maxx, maxy): {bbox_tuple}. "
                    f"Please verify that your data files match the region location."
                )
        return obj

    # NetworkX graph
    if nx is not None and isinstance(obj, nx.Graph):
        try:
            minx, miny, maxx, maxy = bbox_tuple
            keep_nodes = []
            missing_xy = 0
            using_latlon = False

            # Check if we should use lat/lon (when boundary is in EPSG:4326)
            # Normalize CRS string for comparison
            crs_normalized = boundary_crs.upper().replace("EPSG:", "").strip()
            is_geographic_crs = (
                crs_normalized in ("4326", "WGS84") or "4326" in crs_normalized
            )

            for n, data in obj.nodes(data=True):
                # Try x/y first (projected coordinates)
                x = data.get("x")
                y = data.get("y")

                # Fall back to lon/lat if x/y missing and boundary is in geographic CRS
                if x is None or y is None:
                    if is_geographic_crs:
                        # Use lon/lat for geographic CRS (note: lon=x, lat=y)
                        lon = data.get("lon")
                        lat = data.get("lat")
                        if lon is not None and lat is not None:
                            x = lon
                            y = lat
                            using_latlon = True

                    if x is None or y is None:
                        missing_xy += 1
                        continue

                xf = float(x)
                yf = float(y)
                if (minx <= xf <= maxx) and (miny <= yf <= maxy):
                    keep_nodes.append(n)

            sub = obj.subgraph(keep_nodes).copy()

            if missing_xy > 0:
                logger.warning(
                    f"Network crop: {missing_xy} nodes missing x/y/lat/lon coordinates (cannot test bbox containment)"
                )
            if using_latlon:
                logger.debug(
                    f"Network crop: Using lat/lon coordinates (boundary CRS is geographic: {boundary_crs})"
                )

            if strict and sub.number_of_edges() == 0:
                raise ValueError(
                    "Network layer is empty after cropping to region boundary. "
                    "This usually means the network and region do not overlap, or node coordinates are missing."
                )
            return sub
        except Exception as e:
            logger.warning(f"Network crop failed: {e}")
            return obj

    logger.warning(f"Crop not implemented for type: {type(obj)}")
    return obj
