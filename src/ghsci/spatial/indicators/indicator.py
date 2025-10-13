"""Spatial indicator computation.

Note: This module exposes base classes; specific indicators should be
registered via the registry.
"""

import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

import geopandas as gpd
import xarray as xr

from ..storage.backends import DuckDBBackend, StorageBackend

# Optional imports
try:
    import rioxarray
except ImportError:
    rioxarray = None

try:
    from ghsci.settings import settings

    _USER_SETTINGS_AVAILABLE = True
except ImportError:
    settings = None  # type: ignore
    _USER_SETTINGS_AVAILABLE = False

logger = logging.getLogger(__name__)


class Indicator:
    """Base spatial indicator for analysis."""

    _default_use_cache = True

    def __init__(
        self,
        name: str,
        compute_func: Callable,
        description: str = "",
        units: str = "",
        parameters: Dict[str, Any] = None,
        layers: List[str] = None,
    ):
        self.name = name
        self.compute_func = compute_func
        self.description = description
        self.units = units
        self.parameters = parameters or {}
        self._layers = layers or []

    def compute(
        self, layers: Dict[str, Any], use_cache: bool = None, **kwargs
    ) -> Union[gpd.GeoDataFrame, xr.DataArray]:
        """Compute indicator values with optional caching."""
        try:
            params = {**self.parameters, **kwargs}

            # Use cache if enabled and available
            if use_cache is True or (use_cache is None and self._default_use_cache):
                try:
                    from ghsci.caching import cache_key, get_cache

                    cache = get_cache()

                    # Create cache key from layers and parameters
                    key = cache_key(
                        operation=f"indicator_{self.name}",
                        layers=list(layers.keys()),
                        **params,
                    )

                    def compute_with_cache():
                        logger.info(f"Computing indicator: {self.name}")
                        result = self.compute_func(layers, **params)
                        self._validate_result(result)
                        return result

                    result = cache.get(key, compute_with_cache)
                    logger.info(
                        f"Successfully computed {self.name} (cached: {use_cache})"
                    )
                    return result

                except ImportError:
                    logger.debug("Caching not available, computing without cache")
                except Exception as e:
                    logger.warning(
                        f"Cache error for {self.name}, falling back to direct computation: {e}"
                    )

            # Direct computation without cache
            logger.info(f"Computing indicator: {self.name}")
            result = self.compute_func(layers, **params)
            self._validate_result(result)

            logger.info(f"Successfully computed {self.name}")
            return result

        except Exception as e:
            logger.error(f"Error computing indicator {self.name}: {str(e)}")
            raise

    def export_to_file(
        self,
        result: Union[gpd.GeoDataFrame, xr.DataArray],
        filename: str,
        format: str = "parquet",
        output_dir: Optional[str] = None,
    ):
        """Export result to file.

        Vector outputs: Parquet (GeoParquet) recommended; GeoJSON optional.
        Raster outputs: GeoTIFF (COG) or NetCDF.
        """
        if output_dir is None:
            if _USER_SETTINGS_AVAILABLE and settings is not None:
                from ghsci.settings.loader import get_project_output_dir

                try:
                    output_dir = get_project_output_dir()
                except RuntimeError as e:
                    # No active project - raise error instead of using fallback
                    raise RuntimeError(
                        f"No active project selected. Cannot save indicator results. {e}"
                    )
            else:
                raise RuntimeError(
                    "No settings available and no output_dir provided. Cannot save indicator results."
                )

        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)
        filepath = output_path / filename

        # Raster export
        if isinstance(result, xr.DataArray):
            if format.lower() in ["geotiff", "tif", "tiff"]:
                if rioxarray is None:
                    raise ImportError(
                        "rioxarray is required for GeoTIFF export. Install with 'pip install rioxarray'."
                    )
                result.rio.to_raster(str(filepath))
                logger.info(f"Exported {self.name} raster to {filepath}")
            elif format.lower() in ["netcdf", "nc"]:
                result.to_netcdf(str(filepath))
                logger.info(f"Exported {self.name} raster to NetCDF: {filepath}")
            else:
                raise ValueError(f"Unsupported raster format: {format}")
        # Vector export
        elif isinstance(result, gpd.GeoDataFrame):
            if format == "parquet":
                result.to_parquet(filepath)
            elif format == "geojson":
                result.to_file(filepath, driver="GeoJSON")
            else:
                raise ValueError(f"Unsupported vector format: {format}")
            logger.info(f"Exported {self.name} vector to {filepath}")
        else:
            raise ValueError(
                "Can only export GeoDataFrame or xarray.DataArray results to file"
            )

        logger.info(f"Exported {self.name} results to {filepath}")

    def export_to_db(
        self,
        result: Union[gpd.GeoDataFrame, xr.DataArray],
        backend=None,
        table_name: Optional[str] = None,
    ):
        """Export result to database."""
        if backend is None:
            backend = DuckDBBackend()
        elif not isinstance(backend, StorageBackend):
            raise ValueError("backend must be a StorageBackend instance")

        table = table_name or f"{self.name}_results"
        backend.store(result, table)

        logger.info(f"Exported {self.name} results to database table: {table}")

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
            "layers": self._layers,
            "supported_output_formats": self._get_supported_formats(),
            "compute_function": self.compute_func.__name__
            if hasattr(self.compute_func, "__name__")
            else str(self.compute_func),
        }

    def _get_supported_formats(self) -> List[str]:
        """Get supported export formats for this indicator."""
        return ["parquet", "geojson", "geotiff", "netcdf"]

    def __repr__(self) -> str:
        """String representation."""
        return f"Indicator(name='{self.name}', units='{self.units}')"

    @property
    def layers(self) -> List[str]:
        """Get the list of supported layers for this indicator."""
        return self._layers.copy()

    @layers.setter
    def layers(self, value: List[str]) -> None:
        """Set the list of supported layers for this indicator."""
        self._layers = value or []


class VectorIndicator(Indicator):
    """Indicator for vector spatial units."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def plot(
        self,
        result: gpd.GeoDataFrame,
        figsize: Tuple[int, int] = (10, 8),
        title: Optional[str] = None,
        save_path: Optional[str] = None,
        column: Optional[str] = None,
        cmap: str = "viridis",
        show: bool = True,
        **kwargs,
    ) -> None:
        """
        Plot vector indicator results.

        Args:
            result: The computed GeoDataFrame result
            figsize: Figure size as (width, height)
            title: Plot title (uses indicator name if None)
            save_path: Path to save the plot (optional)
            column: Column to use for coloring (uses first numeric column if None)
            cmap: Colormap for the plot
            show: Whether to display the plot (default: True)
            **kwargs: Additional plotting parameters
        """
        try:
            import matplotlib.pyplot as plt
            import numpy as np
        except ImportError:
            raise ImportError(
                "matplotlib and numpy are required for plotting. Install with 'pip install matplotlib numpy'"
            )

        if title is None:
            title = f"{self.name} - {self.units}"

        if column is None:
            numeric_cols = result.select_dtypes(include=[np.number]).columns
            if len(numeric_cols) > 0:
                column = numeric_cols[0]
            else:
                raise ValueError("No numeric columns found for plotting")

        fig, ax = plt.subplots(1, 1, figsize=figsize)

        result.plot(
            column=column,
            ax=ax,
            cmap=cmap,
            legend=True,
            legend_kwds={"label": f"{column} ({self.units})"},
            **kwargs,
        )

        ax.set_title(title)
        ax.set_xlabel("Longitude")
        ax.set_ylabel("Latitude")

        if save_path:
            plt.savefig(save_path, dpi=150, bbox_inches="tight")
            logger.info(f"Plot saved to: {save_path}")

        if show:
            plt.show()


class RasterIndicator(Indicator):
    """Indicator for raster spatial units."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def plot(
        self,
        result: xr.DataArray,
        figsize: Tuple[int, int] = (10, 8),
        title: Optional[str] = None,
        save_path: Optional[str] = None,
        cmap: str = "viridis",
        aspect: str = "equal",
        show: bool = True,
        **kwargs,
    ) -> None:
        """
        Plot raster indicator results.

        Args:
            result: The computed DataArray result
            figsize: Figure size as (width, height)
            title: Plot title (uses indicator name if None)
            save_path: Path to save the plot (optional)
            cmap: Colormap for the plot
            aspect: Aspect ratio for the plot
            show: Whether to display the plot (default: True)
            **kwargs: Additional plotting parameters
        """
        try:
            import matplotlib.pyplot as plt
        except ImportError:
            raise ImportError(
                "matplotlib is required for plotting. Install with 'pip install matplotlib'"
            )

        if title is None:
            title = f"{self.name} - {self.units}"

        fig, ax = plt.subplots(1, 1, figsize=figsize)

        im = ax.imshow(result.values, cmap=cmap, aspect=aspect, **kwargs)

        cbar = plt.colorbar(im, ax=ax)
        cbar.set_label(f"{self.units}")

        ax.set_title(title)

        if save_path:
            plt.savefig(save_path, dpi=150, bbox_inches="tight")
            logger.info(f"Plot saved to: {save_path}")

        if show:
            plt.show()
