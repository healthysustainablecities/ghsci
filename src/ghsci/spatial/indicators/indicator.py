"""Spatial indicator computation."""

from typing import Dict, Any, Union, List, Callable, Optional
import logging
import geopandas as gpd
import xarray as xr
import numpy as np
from pathlib import Path

# Spatial units imports not used in this file - removed to avoid confusion
from ..storage.backends import StorageBackend, DuckDBBackend

# Optional imports
try:
    import rioxarray
except ImportError:
    rioxarray = None

try:
    from ghsci.settings import config
except ImportError:
    config = None

try:
    from ghsci.settings.core_config import CoreConfig
except ImportError:
    CoreConfig = None

logger = logging.getLogger(__name__)


class Indicator:
    """Base spatial indicator for analysis."""
    
    def __init__(
        self,
        name: str,
        compute_func: Callable,
        description: str = "",
        units: str = "",
        parameters: Dict[str, Any] = None,
        required_layers: List[str] = None,
        optional_layers: List[str] = None,
        default_crs: str = None
    ):
        self.name = name
        self.compute_func = compute_func
        self.description = description
        self.units = units
        self.parameters = parameters or {}
        self.required_layers = required_layers or []
        self.optional_layers = optional_layers or []
        
        if config is not None:
            self.default_crs = default_crs or getattr(config, 'default_crs', 'EPSG:4326')
        else:
            self.default_crs = default_crs or 'EPSG:4326'
    
    def compute(
        self,
        layers: Dict[str, Any],
        **kwargs
    ) -> Union[gpd.GeoDataFrame, xr.DataArray]:
        """Compute indicator values."""
        try:
            self._validate_layers(layers)
            
            params = {**self.parameters, **kwargs}
            logger.info(f"Computing indicator: {self.name}")
            result = self.compute_func(layers, **params)
            self._validate_result(result)
            
            logger.info(f"Successfully computed {self.name}")
            return result
            
        except Exception as e:
            logger.error(f"Error computing indicator {self.name}: {str(e)}")
            raise RuntimeError(f"Indicator computation failed for {self.name}: {str(e)}") from e
    
    def export_to_file(self, result: Union[gpd.GeoDataFrame, xr.DataArray], filename: str, format: str = "geojson", output_dir: Optional[str] = None):
        """Export result to file."""
        if output_dir is None:
            if CoreConfig is not None:
                output_dir = CoreConfig.output_dir
            else:
                output_dir = Path.cwd() / "output"
        
        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)
        filepath = output_path / filename
        
        # Raster export
        if isinstance(result, xr.DataArray):
            if format.lower() in ["geotiff", "tif", "tiff"]:
                if rioxarray is None:
                    raise ImportError("rioxarray is required for GeoTIFF export. Install with 'pip install rioxarray'.")
                result.rio.to_raster(str(filepath))
                logger.info(f"Exported {self.name} raster to {filepath}")
            elif format.lower() in ["netcdf", "nc"]:
                result.to_netcdf(str(filepath))
                logger.info(f"Exported {self.name} raster to NetCDF: {filepath}")
            else:
                raise ValueError(f"Unsupported raster format: {format}")
            return
        
        # Vector export
        if not isinstance(result, gpd.GeoDataFrame):
            raise ValueError("Can only export GeoDataFrame or xarray.DataArray results to file")
        
        if format == "csv":
            result.to_csv(filepath, index=False)
        elif format == "geojson":
            result.to_file(filepath, driver="GeoJSON")
        elif format == "shapefile":
            result.to_file(filepath, driver="ESRI Shapefile")
        elif format == "parquet":
            result.to_parquet(filepath)
        else:
            raise ValueError(f"Unsupported format: {format}")
        
        logger.info(f"Exported {self.name} results to {filepath}")
    
    def export_to_db(self, result: Union[gpd.GeoDataFrame, xr.DataArray], backend=None, table_name: Optional[str] = None):
        """Export result to database."""
        if backend is None:
            backend = DuckDBBackend()
        elif not isinstance(backend, StorageBackend):
            raise ValueError("backend must be a StorageBackend instance")
        
        table = table_name or f"{self.name}_results"
        backend.store(result, table)
        
        logger.info(f"Exported {self.name} results to database table: {table}")
    
    def compute_and_store(
        self,
        layers: Dict[str, Any],
        backend=None,
        table_name: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """Compute indicator and store results."""
        result = self.compute(layers, **kwargs)
        
        if backend is None:
            backend = DuckDBBackend()
        elif not isinstance(backend, StorageBackend):
            raise ValueError("backend must be a StorageBackend instance")
        
        table = table_name or f"{self.name}_results"
        backend.store(result, table)
        
        return {
            "result": result,
            "storage": {
                "table": table,
                "rows": len(result) if hasattr(result, '__len__') else 1,
                "summary": {
                    "indicator_name": self.name,
                    "total_units": len(result) if hasattr(result, '__len__') else 1,
                    "table": table,
                    "status": "Success"
                }
            }
        }
    
    def _validate_layers(self, layers: Dict[str, Any]) -> None:
        """Validate required layers."""
        if not isinstance(layers, dict):
            raise ValueError("layers must be a dictionary")
        
        # Check required layers
        missing_layers = [layer for layer in self.required_layers if layer not in layers]
        if missing_layers:
            raise ValueError(f"Missing required layers for {self.name}: {missing_layers}")
        
        # Check for unsupported layers
        unsupported_layers = [layer for layer in layers.keys() 
                            if layer not in self.required_layers and layer not in self.optional_layers]
        if unsupported_layers:
            logger.warning(f"Unsupported layers provided for {self.name}: {unsupported_layers}")
    
    def get_supported_layers(self) -> Dict[str, List[str]]:
        """Get all supported layers."""
        return {
            "required": self.required_layers.copy(),
            "optional": self.optional_layers.copy()
        }
    
    def get_all_supported_layers(self) -> List[str]:
        """Get all supported layer names."""
        return self.required_layers + self.optional_layers
    
    def _validate_result(self, result: Union[gpd.GeoDataFrame, xr.DataArray]) -> None:
        """Validate computation result."""
        if result is None:
            raise ValueError("Indicator computation returned None")
        
        if isinstance(result, gpd.GeoDataFrame):
            if len(result) == 0:
                raise ValueError("Result GeoDataFrame is empty")
        elif isinstance(result, xr.DataArray):
            if result.size == 0:
                raise ValueError("Result DataArray is empty")
        else:
            raise ValueError("Result must be GeoDataFrame or xarray.DataArray")
    
    def get_metadata(self) -> Dict[str, Any]:
        """Get indicator metadata."""
        return {
            "name": self.name,
            "description": self.description,
            "units": self.units,
            "parameters": self.parameters,
            "required_layers": self.required_layers,
            "optional_layers": self.optional_layers,
            "default_crs": self.default_crs
        }
    
    def __repr__(self) -> str:
        """String representation."""
        return f"Indicator(name='{self.name}', units='{self.units}')"


class VectorIndicator(Indicator):
    """Indicator for vector spatial units."""
    
    def compute(
        self,
        layers: Dict[str, Any],
        **kwargs
    ) -> gpd.GeoDataFrame:
        """Compute indicator values with vector spatial units."""
        return super().compute(layers, **kwargs)


class RasterIndicator(Indicator):
    """Indicator for raster spatial units."""
    
    def compute(
        self,
        layers: Dict[str, Any],
        **kwargs
    ) -> xr.DataArray:
        """Compute indicator values with raster spatial units."""
        return super().compute(layers, **kwargs)