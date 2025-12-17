"""CRS validation utilities for indicator computation pipeline.

This module provides comprehensive CRS validation and normalization functions
to ensure all layers in indicator computations are in the same coordinate
reference system, with proper fallback to EPSG:4326 (WGS84) as default.
"""

import logging
from typing import Any, Dict, List, Optional, Tuple, Union

import geopandas as gpd
import networkx as nx
import numpy as np
import xarray as xr
from pyproj import CRS
from pyproj.exceptions import CRSError

logger = logging.getLogger(__name__)

# Default CRS for fallback
DEFAULT_CRS = "EPSG:4326"

# Common CRS aliases that should be normalized to EPSG:4326
WGS84_ALIASES = {
    "WGS84",
    "WGS 84",
    "EPSG:4326",
    "EPSG:4326",
    "4326",
    'GEOGCS["WGS 84"',
    'GEOGCS["WGS84"',
}


class CRSValidationError(Exception):
    """Raised when CRS validation fails."""

    pass


class CRSInconsistencyError(Exception):
    """Raised when layers have inconsistent CRS."""

    pass


def validate_and_normalize_crs(
    layers: Dict[str, Any],
    target_crs: Optional[str] = None,
    default_crs: str = DEFAULT_CRS,
    strict: bool = True,
) -> Tuple[Dict[str, Any], str]:
    """
    Validate and normalize CRS for all layers in indicator computation.

    Args:
        layers: Dictionary of layer name -> layer object
        target_crs: Target CRS to normalize to. If None, uses the most common CRS
        default_crs: Default CRS to use if no CRS is specified (default: EPSG:4326)
        strict: If True, raises error on CRS inconsistencies. If False, normalizes to target_crs

    Returns:
        Tuple of (normalized_layers, final_crs)

    Raises:
        CRSValidationError: If CRS validation fails
        CRSInconsistencyError: If layers have inconsistent CRS and strict=True
    """
    if not layers:
        return layers, default_crs

    # Extract CRS information from all layers
    layer_crs_info = {}
    for name, layer in layers.items():
        crs_info = _extract_crs_info(layer, name)
        layer_crs_info[name] = crs_info

    # Determine target CRS
    if target_crs is None:
        target_crs = _determine_target_crs(layer_crs_info, default_crs)

    # Validate target CRS
    target_crs = _normalize_crs_string(target_crs)

    # Check for CRS consistency
    if strict:
        _validate_crs_consistency(layer_crs_info, target_crs)

    # Normalize all layers to target CRS
    normalized_layers = {}
    for name, layer in layers.items():
        normalized_layer = _normalize_layer_crs(layer, target_crs, name)
        normalized_layers[name] = normalized_layer

    logger.info(f"Successfully normalized {len(layers)} layers to CRS: {target_crs}")
    return normalized_layers, target_crs


def _extract_crs_info(layer: Any, layer_name: str) -> Dict[str, Any]:
    """Extract CRS information from a layer object."""
    crs_info = {
        "name": layer_name,
        "crs": None,
        "crs_string": None,
        "has_crs": False,
        "layer_type": None,
        "error": None,
    }

    try:
        # GeoPandas GeoDataFrame
        if isinstance(layer, gpd.GeoDataFrame):
            crs_info["layer_type"] = "geopandas"
            if hasattr(layer, "crs") and layer.crs is not None:
                crs_info["crs"] = layer.crs
                crs_info["crs_string"] = str(layer.crs)
                crs_info["has_crs"] = True

        # xarray DataArray with rioxarray
        elif isinstance(layer, xr.DataArray) and hasattr(layer, "rio"):
            crs_info["layer_type"] = "xarray"
            if hasattr(layer.rio, "crs") and layer.rio.crs is not None:
                crs_info["crs"] = layer.rio.crs
                crs_info["crs_string"] = str(layer.rio.crs)
                crs_info["has_crs"] = True

        # NetworkX Graph
        elif isinstance(layer, nx.Graph):
            crs_info["layer_type"] = "networkx"
            if "crs" in layer.graph:
                crs_info["crs"] = layer.graph["crs"]
                crs_info["crs_string"] = str(layer.graph["crs"])
                crs_info["has_crs"] = True

        # Generic object with CRS attribute
        elif hasattr(layer, "crs") and layer.crs is not None:
            crs_info["layer_type"] = "generic"
            crs_info["crs"] = layer.crs
            crs_info["crs_string"] = str(layer.crs)
            crs_info["has_crs"] = True

        # Check metadata for CRS
        elif hasattr(layer, "metadata") and isinstance(layer.metadata, dict):
            crs_info["layer_type"] = "metadata"
            if "crs" in layer.metadata:
                crs_info["crs"] = layer.metadata["crs"]
                crs_info["crs_string"] = str(layer.metadata["crs"])
                crs_info["has_crs"] = True

        else:
            crs_info["layer_type"] = "unknown"
            crs_info["error"] = "No CRS information found"

    except Exception as e:
        crs_info["error"] = str(e)
        logger.warning(f"Error extracting CRS from layer '{layer_name}': {e}")

    return crs_info


def _determine_target_crs(
    layer_crs_info: Dict[str, Dict[str, Any]], default_crs: str
) -> str:
    """Determine the target CRS based on layer CRS information."""
    # Count CRS occurrences
    crs_counts = {}
    for info in layer_crs_info.values():
        if info["has_crs"] and info["crs_string"]:
            crs_str = _normalize_crs_string(info["crs_string"])
            crs_counts[crs_str] = crs_counts.get(crs_str, 0) + 1

    if not crs_counts:
        logger.warning(
            f"No CRS information found in any layer, using default: {default_crs}"
        )
        return default_crs

    # Return the most common CRS
    most_common_crs = max(crs_counts.items(), key=lambda x: x[1])[0]
    logger.info(
        f"Most common CRS among layers: {most_common_crs} (used by {crs_counts[most_common_crs]} layers)"
    )
    return most_common_crs


def _validate_crs_consistency(
    layer_crs_info: Dict[str, Dict[str, Any]], target_crs: str
) -> None:
    """Validate that all layers have consistent CRS."""
    inconsistent_layers = []

    for name, info in layer_crs_info.items():
        if not info["has_crs"]:
            inconsistent_layers.append(f"{name}: No CRS information")
        elif info["crs_string"]:
            normalized_crs = _normalize_crs_string(info["crs_string"])
            if normalized_crs != target_crs:
                inconsistent_layers.append(
                    f"{name}: {info['crs_string']} != {target_crs}"
                )

    if inconsistent_layers:
        error_msg = f"CRS inconsistency detected:\n" + "\n".join(
            f"  - {layer}" for layer in inconsistent_layers
        )
        raise CRSInconsistencyError(error_msg)


def _normalize_crs_string(crs: Union[str, int, CRS]) -> str:
    """Normalize CRS string to standard format."""
    if crs is None:
        return DEFAULT_CRS

    try:
        # Convert to CRS object for validation
        if isinstance(crs, (str, int)):
            crs_obj = CRS.from_user_input(crs)
        elif isinstance(crs, CRS):
            crs_obj = crs
        else:
            crs_obj = CRS.from_user_input(str(crs))

        # Convert to EPSG code if possible, otherwise use WKT
        try:
            epsg_code = crs_obj.to_epsg()
            if epsg_code:
                return f"EPSG:{epsg_code}"
        except Exception:
            pass

        # Check if it's WGS84
        wgs84_crs = CRS.from_epsg(4326)
        if crs_obj.equals(wgs84_crs):
            return DEFAULT_CRS

        # Return as string
        return str(crs_obj)

    except CRSError as e:
        logger.warning(f"Invalid CRS '{crs}': {e}, using default: {DEFAULT_CRS}")
        return DEFAULT_CRS
    except Exception as e:
        logger.warning(
            f"Error normalizing CRS '{crs}': {e}, using default: {DEFAULT_CRS}"
        )
        return DEFAULT_CRS


def get_processing_crs_from_params(
    parameters: Optional[Dict[str, Any]], *, default_crs: Optional[str] = None
) -> Optional[str]:
    """
    Select a processing CRS from request parameters with a fallback.

    This is intentionally separate from the layer-based CRS inference in
    `validate_and_normalize_crs(...)`:
    - Here we pick a CRS from user-requested parameters (e.g. `processing_crs`)
      or a caller-provided fallback (e.g. project/user default CRS).
    - We normalize via the existing `_normalize_crs_string(...)` utility.

    Args:
        parameters: Request/Task parameters dict (may contain `processing_crs`).
        default_crs: Fallback CRS string if not provided in parameters.

    Returns:
        Normalized CRS string, or None if neither parameters nor fallback specify a CRS.
    """
    processing_crs = (parameters or {}).get("processing_crs") or default_crs
    if not processing_crs:
        return None
    return _normalize_crs_string(processing_crs)


def _normalize_layer_crs(layer: Any, target_crs: str, layer_name: str) -> Any:
    """Normalize a single layer to target CRS."""
    try:
        # GeoPandas GeoDataFrame
        if isinstance(layer, gpd.GeoDataFrame):
            if layer.crs is None:
                logger.info(f"Setting CRS for layer '{layer_name}' to {target_crs}")
                return layer.set_crs(target_crs)
            elif str(layer.crs) != target_crs:
                logger.info(
                    f"Transforming layer '{layer_name}' from {layer.crs} to {target_crs}"
                )
                return layer.to_crs(target_crs)
            else:
                return layer

        # xarray DataArray with rioxarray
        elif isinstance(layer, xr.DataArray) and hasattr(layer, "rio"):
            if not hasattr(layer.rio, "crs") or layer.rio.crs is None:
                logger.info(f"Setting CRS for layer '{layer_name}' to {target_crs}")
                return layer.rio.write_crs(target_crs)
            elif str(layer.rio.crs) != target_crs:
                logger.info(
                    f"Transforming layer '{layer_name}' from {layer.rio.crs} to {target_crs}"
                )
                return layer.rio.reproject(target_crs)
            else:
                return layer

        # NetworkX Graph
        elif isinstance(layer, nx.Graph):
            if "crs" not in layer.graph or layer.graph["crs"] != target_crs:
                logger.info(f"Updating CRS for layer '{layer_name}' to {target_crs}")
                layer_copy = layer.copy()
                layer_copy.graph["crs"] = target_crs
                return layer_copy
            else:
                return layer

        # Generic object with CRS attribute
        elif hasattr(layer, "crs"):
            if layer.crs is None:
                logger.info(f"Setting CRS for layer '{layer_name}' to {target_crs}")
                layer.crs = target_crs
            elif str(layer.crs) != target_crs:
                logger.info(
                    f"Transforming layer '{layer_name}' from {layer.crs} to {target_crs}"
                )
                if hasattr(layer, "to_crs"):
                    return layer.to_crs(target_crs)
                else:
                    logger.warning(
                        f"Layer '{layer_name}' cannot be transformed, updating CRS attribute only"
                    )
                    layer.crs = target_crs
            return layer

        # Update metadata if available
        elif hasattr(layer, "metadata") and isinstance(layer.metadata, dict):
            layer.metadata["crs"] = target_crs
            logger.info(
                f"Updated CRS in metadata for layer '{layer_name}' to {target_crs}"
            )
            return layer

        else:
            logger.warning(
                f"Cannot normalize CRS for layer '{layer_name}' (type: {type(layer)})"
            )
            return layer

    except Exception as e:
        logger.error(f"Error normalizing CRS for layer '{layer_name}': {e}")
        raise CRSValidationError(
            f"Failed to normalize CRS for layer '{layer_name}': {e}"
        )


def validate_crs_string(crs: Union[str, int, CRS]) -> bool:
    """
    Validate if a CRS string is valid.

    Args:
        crs: CRS string, EPSG code, or CRS object

    Returns:
        True if valid, False otherwise
    """
    try:
        if isinstance(crs, CRS):
            return True
        CRS.from_user_input(crs)
        return True
    except (CRSError, ValueError, TypeError):
        return False


def get_crs_info(crs: Union[str, int, CRS]) -> Dict[str, Any]:
    """
    Get detailed information about a CRS.

    Args:
        crs: CRS string, EPSG code, or CRS object

    Returns:
        Dictionary with CRS information
    """
    try:
        if isinstance(crs, CRS):
            crs_obj = crs
        else:
            crs_obj = CRS.from_user_input(crs)

        info = {
            "valid": True,
            "crs_string": str(crs_obj),
            "is_geographic": crs_obj.is_geographic,
            "is_projected": crs_obj.is_projected,
            "is_compound": crs_obj.is_compound,
            "area_of_use": None,
            "datum": None,
            "epsg_code": None,
        }

        try:
            info["epsg_code"] = crs_obj.to_epsg()
        except Exception:
            pass

        try:
            info["area_of_use"] = crs_obj.area_of_use
        except Exception:
            pass

        try:
            info["datum"] = crs_obj.datum
        except Exception:
            pass

        return info

    except Exception as e:
        return {"valid": False, "error": str(e), "crs_string": str(crs)}


def get_table_crs_from_schema(
    connection: Any, schema: str, table: str
) -> Optional[str]:
    """
    Get CRS string for a table from the crs_schema metadata table.

    This is a reusable utility function that queries the crs_schema table
    to retrieve the CRS information for a given schema.table combination.
    Follows the same pattern as DuckDBBackend._get_crs_info() but as a
    standalone utility function for use across the codebase.

    Args:
        connection: DuckDB connection object (or any object with execute() method)
        schema: Schema name
        table: Table name

    Returns:
        CRS string if found, None if not found or on error

    Example:
        >>> conn = duckdb.connect("database.duckdb")
        >>> crs = get_table_crs_from_schema(conn, "public", "my_table")
        >>> if crs:
        ...     print(f"Table CRS: {crs}")
    """
    try:
        sql = """
        SELECT crs
        FROM crs_schema
        WHERE table_name = ? AND schema_name = ?
        """
        row = connection.execute(sql, (table, schema)).fetchone()
        if row and row[0]:
            return str(row[0])
    except (ValueError, TypeError) as e:
        logger.debug(f"Invalid CRS data format for {schema}.{table}: {e}")
    except Exception as e:
        logger.debug(f"Could not get CRS from crs_schema for {schema}.{table}: {e}")
    return None


def log_crs_summary(layers: Dict[str, Any]) -> None:
    """Log a summary of CRS information for all layers."""
    logger.info("=== CRS Summary ===")

    for name, layer in layers.items():
        crs_info = _extract_crs_info(layer, name)

        if crs_info["has_crs"]:
            logger.info(
                f"Layer '{name}' ({crs_info['layer_type']}): {crs_info['crs_string']}"
            )
        else:
            logger.warning(
                f"Layer '{name}' ({crs_info['layer_type']}): No CRS information"
            )
            if crs_info["error"]:
                logger.warning(f"  Error: {crs_info['error']}")

    logger.info("==================")
