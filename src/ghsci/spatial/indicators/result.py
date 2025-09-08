"""Standardized indicator result wrapper (optional for future use)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Tuple

# Core dependencies - imported at module level for better error handling
try:
    import geopandas as gpd
    import numpy as np
    import rioxarray  # noqa: F401
    import xarray as xr

    HAS_SPATIAL_DEPS = True
except ImportError:
    HAS_SPATIAL_DEPS = False


@dataclass(frozen=True)
class IndicatorResult:
    id: str
    name: str
    version: str
    units: str
    parameters: Mapping[str, Any]
    produced_at: str
    payload: Any  # GeoDataFrame | DataFrame | xarray.DataArray
    requested_bbox: Optional[Tuple[float, float, float, float]] = None
    requested_bbox_crs: Optional[str] = None
    requested_place: Optional[str] = None
    processing_crs: Optional[str] = None
    layers: Optional[Mapping[str, Any]] = None

    def save(self, directory: str | Path, basename: Optional[str] = None) -> Path:
        """Save payload and sidecar metadata JSON.

        - Vector payloads saved as GeoJSON. Raster payloads saved as GeoTIFF (if available) else NetCDF.
        - Metadata saved alongside as <basename>.json.
        """
        from .registry import parameters_hash

        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)

        # Create a deterministic base name
        base = basename or f"{self.id}_{parameters_hash(self.parameters)}"
        meta_path = directory / f"{base}.json"

        # Save payload
        if isinstance(self.payload, gpd.GeoDataFrame):
            # Write GeoParquet only (Arrow-native). No GeoJSON fallback.
            data_path = directory / f"{base}.parquet"
            self.payload.to_parquet(data_path)
        elif isinstance(self.payload, xr.DataArray):
            # Write Cloud Optimized GeoTIFF by default (fallbacks if needed)
            data_path = directory / f"{base}.tif"
            try:
                # Use rio-cogeo to create a proper COG (avoids strict GDAL/libgdal alignment)
                import logging

                import rasterio
                from affine import Affine
                from rio_cogeo.cogeo import cog_translate
                from rio_cogeo.profiles import cog_profiles

                da = self.payload
                vals = da.values
                transform = da.rio.transform()
                crs = da.rio.crs

                tmp_path = str(data_path).replace(".tif", ".tmp.tif")
                with rasterio.open(
                    tmp_path,
                    "w",
                    driver="GTiff",
                    height=vals.shape[0],
                    width=vals.shape[1],
                    count=1,
                    dtype=vals.dtype,
                    crs=crs.to_string() if crs is not None else None,
                    transform=Affine.from_gdal(
                        transform.c,
                        transform.a,
                        transform.b,
                        transform.f,
                        transform.d,
                        transform.e,
                    ),
                ) as dst:
                    dst.write(vals, 1)

                profile = cog_profiles.get("deflate")
                profile.update({"blocksize": 512})

                cog_translate(
                    tmp_path,
                    str(data_path),
                    dst_kwargs=profile,
                    overview_resampling="average",
                    in_memory=False,
                    quiet=True,
                )

                try:
                    import os

                    os.remove(tmp_path)
                except Exception:
                    pass

            except Exception as e:
                # Warn and fallback to GeoTIFF via rioxarray if COG creation fails
                import logging

                logging.getLogger(__name__).warning(
                    "COG creation via rio-cogeo failed; falling back to GeoTIFF. Error: %s",
                    e,
                )
                try:
                    self.payload.rio.to_raster(str(data_path))
                except (ValueError, OSError):
                    # Final fallback to NetCDF
                    data_path = directory / f"{base}.nc"
                    self.payload.to_netcdf(str(data_path))
        else:
            data_path = directory / f"{base}.bin"
            with open(data_path, "wb") as f:
                f.write(b"")

        # Save metadata
        metadata = {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "units": self.units,
            "requested_bbox": self.requested_bbox,
            "requested_bbox_crs": self.requested_bbox_crs,
            "parameters": self.parameters,
            "produced_at": self.produced_at,
            "payload_path": str(data_path),
            "layers": self.layers or {},
        }
        if self.processing_crs is not None:
            metadata["processing_crs"] = self.processing_crs
        if self.requested_place is not None:
            metadata["requested_place"] = self.requested_place
        meta_path.write_text(json.dumps(metadata, indent=2))
        return data_path

    def validate(
        self, *, expected_columns: Optional[list[str]] = None, min_rows: int = 1
    ) -> Mapping[str, Any]:
        """Validate structure of this result.

        - For vector results (GeoDataFrame) check type, row count, optional columns, nulls
        - For raster results (xarray.DataArray) check dims, finite values
        """
        report = {"is_valid": True, "errors": [], "warnings": []}

        if not HAS_SPATIAL_DEPS:
            # Minimal validation without heavy deps
            if self.payload is None:
                report["is_valid"] = False
                report["errors"].append("Payload is None")
            return report

        if isinstance(self.payload, gpd.GeoDataFrame):
            gdf = self.payload
            if len(gdf) < min_rows:
                report["is_valid"] = False
                report["errors"].append(
                    f"Result has {len(gdf)} rows, minimum required: {min_rows}"
                )
            if expected_columns:
                missing = [c for c in expected_columns if c not in gdf.columns]
                if missing:
                    report["warnings"].append(f"Missing expected columns: {missing}")
            if gdf.isnull().any().any():
                report["warnings"].append("Result contains null values")
        elif isinstance(self.payload, xr.DataArray):
            da = self.payload
            if da.size == 0:
                report["is_valid"] = False
                report["errors"].append("Raster payload is empty")
            # Check for non-finite values in raster data
            if not np.isfinite(da.values).all():
                report["warnings"].append(
                    "Raster contains non-finite values (NaN, inf)"
                )
        # Other payload types: best-effort only

        return report
