from __future__ import annotations

from typing import Any, Dict

from ghsci.spatial.indicators import indicator
from ghsci.spatial.params import GridOptions, PopulationOptions
import numpy as np
import logging
from rasterio.enums import Resampling

logger = logging.getLogger(__name__)


@indicator(
    id="population_per_sqkm",
    name="Population per sqkm",
    units="people/km^2",
    description="Population density per square kilometer using GHS-POP raster.",
    defaults={"processing_crs": None},
    layers=["population"],
)
def compute_population_per_sqkm(layers: Dict[str, Any], **kwargs):
    da = layers.get("population")
    
    if da is None:
        raise ValueError("Missing required 'population' layer (xarray.DataArray)")
    
    src_crs = da.rio.crs
    processing_crs = kwargs.get("processing_crs")
    # Determine target CRS: indicator param if provided, else UTM estimate for accuracy
    projected_crs = processing_crs or da.rio.estimate_utm_crs()

    # Reproject counts to projected grid using sum to preserve totals
    if projected_crs is not None and str(src_crs) != str(projected_crs):
        da_proj = da.rio.reproject(projected_crs, resampling=Resampling.sum)
        logger.info(f"Reprojected counts from {src_crs} to UTM {projected_crs} (sum resampling)")
    else:
        da_proj = da

    # Pixel area in km^2 (resolution is in meters in projected CRS)
    x_res, y_res = da_proj.rio.resolution()
    cell_area_km2 = abs(x_res) * abs(y_res) / 1_000_000.0
    if not np.isfinite(cell_area_km2) or cell_area_km2 <= 0:
        raise ValueError(f"Invalid pixel area from resolution ({x_res}, {y_res})")

    # Density is intensive: people per pixel / area_km2
    per_sqkm_proj = da_proj.astype(np.float32).fillna(0.0) / cell_area_km2
    
    if projected_crs is not None and str(src_crs) != str(projected_crs):
        per_sqkm = per_sqkm_proj.rio.reproject(src_crs, resampling=Resampling.bilinear)
        per_sqkm = per_sqkm.where(per_sqkm >= 0, 0)
    else:
        per_sqkm = per_sqkm_proj

    per_sqkm.name = "population_per_sqkm"
    per_sqkm.attrs["units"] = "people/km^2"
    return per_sqkm
