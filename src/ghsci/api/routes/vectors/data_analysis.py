"""Data analysis module for vector styling.

This module provides functionality for:
- Analyzing vector data attributes for styling
- Calculating statistics (min, max, mean, percentiles)
- Generating color stops and styling recommendations
- Basic validation of data suitability for styling
"""

import logging
from typing import Any, Dict, List, Optional, Tuple

import geopandas as gpd
import numpy as np
import pandas as pd
from fastapi import HTTPException

from .cache_analysis import analysis_cache
from .readers import read_vector_with_bbox
from .utils import resolve_and_validate_path

logger = logging.getLogger(__name__)


class DataAnalyzer:
    """Analyzes vector data for styling purposes."""

    def __init__(self):
        self.cache = analysis_cache  # Use the global cache instance

    async def analyze_attribute(
        self,
        path: str,
        attribute: str,
        method: str = "quantiles",
        sample_size: int = 10000,
    ) -> Dict[str, Any]:
        """
        Analyze a specific attribute in vector data for styling.

        Args:
            path: Path to vector dataset
            attribute: Attribute name to analyze
            method: Analysis method (quantiles, equal-interval, natural-breaks)
            sample_size: Maximum number of features to sample for analysis

        Returns:
            Dictionary with statistics and styling recommendations
        """
        try:
            # Check cache first
            cache_key = f"{path}:{attribute}:{method}"
            cached_result = self.cache.get(cache_key)
            if cached_result is not None:
                logger.debug(f"Using cached analysis for {cache_key}")
                return cached_result

            # Load data
            gdf = await self._load_vector_data(path, sample_size)

            # Basic validation
            if not self._validate_attribute(gdf, attribute):
                raise HTTPException(
                    status_code=400,
                    detail=f"Attribute '{attribute}' not found or insufficient data for styling",
                )

            # Extract numeric values
            values = self._extract_numeric_values(gdf, attribute)

            if len(values) == 0:
                raise HTTPException(
                    status_code=400,
                    detail=f"No numeric values found for attribute '{attribute}'",
                )

            # Calculate basic statistics
            stats = self._calculate_basic_statistics(values)

            # Combine results (NO styling recommendations - that's frontend's job)
            result = {
                **stats,
                "attribute": attribute,
                "method": method,
                "sample_size": len(values),
                "total_features": len(gdf),
            }

            # Cache result
            self.cache.set(cache_key, result)
            logger.info(
                f"Analyzed {attribute} in {path}: {len(values)} values, range {stats['min']:.2f}-{stats['max']:.2f}"
            )

            return result

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Data analysis failed for {path}:{attribute}: {e}")
            raise HTTPException(status_code=500, detail=f"Analysis failed: {str(e)}")

    async def _load_vector_data(self, path: str, sample_size: int) -> gpd.GeoDataFrame:
        """Load vector data with sampling for performance."""
        try:
            # Resolve and validate path
            resolved_path = resolve_and_validate_path(path)

            # Load data - handle different file formats
            if str(resolved_path).endswith(".parquet"):
                # For Parquet files, use geopandas which handles geometry properly
                gdf = gpd.read_parquet(resolved_path)
            else:
                # For other formats, use geopandas directly
                gdf = gpd.read_file(resolved_path)

            # Sample data if too large
            if len(gdf) > sample_size:
                gdf = gdf.sample(n=sample_size, random_state=42)
                logger.debug(f"Sampled {sample_size} features from {len(gdf)} total")

            return gdf

        except Exception as e:
            logger.error(f"Failed to load vector data from {path}: {e}")
            raise HTTPException(
                status_code=404, detail=f"Could not load vector data: {str(e)}"
            )

    def _validate_attribute(self, gdf: gpd.GeoDataFrame, attribute: str) -> bool:
        """
        Basic validation: check if attribute exists and has enough data.

        Args:
            gdf: GeoDataFrame
            attribute: Attribute name to validate

        Returns:
            True if attribute is suitable for styling
        """
        # Check if attribute exists
        if attribute not in gdf.columns:
            logger.warning(f"Attribute '{attribute}' not found in data")
            return False

        # Check if we have enough non-null values
        non_null_count = gdf[attribute].notna().sum()
        if non_null_count < 10:  # Minimum threshold
            logger.warning(
                f"Not enough non-null values for '{attribute}': {non_null_count}"
            )
            return False

        return True

    def _extract_numeric_values(
        self, gdf: gpd.GeoDataFrame, attribute: str
    ) -> List[float]:
        """Extract numeric values from the attribute column."""
        try:
            # Convert to numeric, coercing errors to NaN
            numeric_series = pd.to_numeric(gdf[attribute], errors="coerce")

            # Remove NaN values
            values = numeric_series.dropna().tolist()

            return values

        except Exception as e:
            logger.error(f"Failed to extract numeric values from '{attribute}': {e}")
            return []

    def _calculate_basic_statistics(self, values: List[float]) -> Dict[str, Any]:
        """Calculate basic statistics for the values."""
        if not values:
            return {}

        values_array = np.array(values)

        return {
            "min": float(np.min(values_array)),
            "max": float(np.max(values_array)),
            "mean": float(np.mean(values_array)),
            "median": float(np.median(values_array)),
            "std": float(np.std(values_array)),
            "count": len(values),
            "is_numeric": True,
            "is_categorical": len(set(values)) < 20,  # Heuristic for categorical data
        }

    # REMOVED: All styling-related methods - that's frontend's responsibility!


# Global analyzer instance
data_analyzer = DataAnalyzer()
