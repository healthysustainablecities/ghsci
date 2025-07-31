"""Helper functions for indicators."""

import numpy as np
import geopandas as gpd
from typing import Dict, Any, List


def aggregate_indicators(
    results: List[gpd.GeoDataFrame], 
    aggregation_method: str = "mean"
) -> gpd.GeoDataFrame:
    """Aggregate multiple indicator results."""
    if not results:
        raise ValueError("No results to aggregate")
    
    if aggregation_method not in ["mean", "sum", "median", "min", "max"]:
        raise ValueError(f"Unsupported aggregation method: {aggregation_method}")
    
    # Get common columns (excluding geometry)
    common_cols = set.intersection(*[set(df.columns) for df in results])
    common_cols.discard('geometry')
    
    if not common_cols:
        raise ValueError("No common columns found across results")
    
    # Aggregate each column
    aggregated_data = {}
    for col in common_cols:
        values = [df[col].values for df in results]
        if aggregation_method == "mean":
            aggregated_data[col] = np.mean(values, axis=0)
        elif aggregation_method == "sum":
            aggregated_data[col] = np.sum(values, axis=0)
        elif aggregation_method == "median":
            aggregated_data[col] = np.median(values, axis=0)
        elif aggregation_method == "min":
            aggregated_data[col] = np.min(values, axis=0)
        elif aggregation_method == "max":
            aggregated_data[col] = np.max(values, axis=0)
    
    # Use geometry from first result
    aggregated_data['geometry'] = results[0].geometry
    
    aggregated = gpd.GeoDataFrame(aggregated_data, crs=results[0].crs)
    return aggregated


def validate_indicator_results(
    result: gpd.GeoDataFrame,
    expected_columns: List[str] = None,
    min_rows: int = 1
) -> Dict[str, Any]:
    """Validate indicator computation results."""
    validation = {
        "is_valid": True,
        "errors": [],
        "warnings": []
    }
    
    if not isinstance(result, gpd.GeoDataFrame):
        validation["is_valid"] = False
        validation["errors"].append("Result is not a GeoDataFrame")
        return validation
    
    if len(result) < min_rows:
        validation["is_valid"] = False
        validation["errors"].append(f"Result has {len(result)} rows, minimum required: {min_rows}")
    
    if expected_columns:
        missing_cols = [col for col in expected_columns if col not in result.columns]
        if missing_cols:
            validation["warnings"].append(f"Missing expected columns: {missing_cols}")
    
    if result.isnull().any().any():
        validation["warnings"].append("Result contains null values")
    
    return validation


def create_indicator_summary(
    results: Dict[str, Any],
    include_statistics: bool = True
) -> Dict[str, Any]:
    """Create summary of indicator results."""
    summary = {
        "indicator_name": results.get("indicator_name", "unknown"),
        "computation_time": results.get("computation_time"),
        "total_units": results.get("total_units", 0),
        "status": results.get("status", "Unknown")
    }
    
    if include_statistics and "result" in results:
        result_data = results["result"]
        if hasattr(result_data, 'columns'):
            numeric_cols = result_data.select_dtypes(include=[np.number]).columns
            if len(numeric_cols) > 0:
                summary["statistics"] = {}
                for col in numeric_cols:
                    summary["statistics"][col] = {
                        "mean": float(result_data[col].mean()),
                        "std": float(result_data[col].std()),
                        "min": float(result_data[col].min()),
                        "max": float(result_data[col].max()),
                        "count": int(result_data[col].count())
                    }
    
    return summary