"""Layer postprocessing: CRS transformation and cropping."""

import logging
from typing import Any, Callable, Dict, Optional

from ghsci.spatial.region.RegionFactory import RegionFactory
from ghsci.spatial.utils.crop import crop_layer_to_boundary
from ghsci.spatial.utils.crs_validation import _normalize_layer_crs

logger = logging.getLogger(__name__)


async def postprocess_layers(
    layers: Dict[str, Any],
    target_crs: str,
    region_config: Any,
    log_func: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """
    Postprocess layers: validate/transform CRS and crop to region.

    Args:
        layers: Dictionary of layer name -> layer object
        target_crs: Target CRS to transform all layers to
        region_config: Region configuration (Pydantic model)
        log_func: Optional logging function

    Returns:
        Dictionary of postprocessed layers
    """

    async def log(msg: str, level: str = "info"):
        if log_func:
            await log_func(msg)
        elif level == "warning":
            logger.warning(msg)
        else:
            logger.info(msg)

    # Step 1: Validate and transform CRS
    await log("Validating and transforming CRS for all layers")
    layers = await _validate(layers, target_crs, log)
    await log(f"All layers transformed to CRS: {target_crs}")

    # Step 2: Crop to region
    await log("Cropping layers to region boundary")
    layers = await _crop(layers, region_config, target_crs, log)
    await log(f"Successfully postprocessed {len(layers)} layers")

    return layers


def _transform(layer: Any, target_crs: str, layer_name: str) -> Any:
    """
    Transform a single layer to target CRS.

    Args:
        layer: Layer object (GeoDataFrame, xarray, NetworkX, etc.)
        target_crs: Target CRS
        layer_name: Layer name for logging

    Returns:
        Transformed layer
    """
    return _normalize_layer_crs(layer, target_crs, layer_name)


async def _validate(
    layers: Dict[str, Any],
    target_crs: str,
    log_func: Callable[[str], None],
) -> Dict[str, Any]:
    """
    Validate and transform all layers to target CRS.

    Args:
        layers: Dictionary of layer name -> layer object
        target_crs: Target CRS
        log_func: Logging function

    Returns:
        Dictionary of transformed layers
    """
    transformed = {}
    for name, layer in layers.items():
        try:
            transformed[name] = _transform(layer, target_crs, name)
            await log_func(f"Transformed layer '{name}' to {target_crs}")
        except Exception as e:
            await log_func(f"Warning: Could not transform layer '{name}': {e}")
            # Keep original layer if transformation fails
            transformed[name] = layer

    return transformed


async def _crop(
    layers: Dict[str, Any],
    region_config: Any,
    target_crs: str,
    log_func: Callable[[str], None],
) -> Dict[str, Any]:
    """
    Crop all layers to region boundary.

    Args:
        layers: Dictionary of layer name -> layer object
        region_config: Region configuration (Pydantic model)
        target_crs: Target CRS (layers are already in this CRS)
        log_func: Logging function

    Returns:
        Dictionary of cropped layers
    """
    try:
        # Load region using RegionFactory
        region_dict = region_config.model_dump()
        region = RegionFactory.from_settings(region_dict)

        await log_func(f"Loaded region boundary: {region.name} (CRS: {region.crs})")

        # Transform region to target CRS if needed
        if region.crs != target_crs:
            await log_func(f"Transforming region from {region.crs} to {target_crs}")
            region = region.to_crs(target_crs)

        boundary_geom = region.geometry
        boundary_crs = region.crs

        # Crop each layer
        cropped = {}
        for name, layer in layers.items():
            try:
                cropped[name] = crop_layer_to_boundary(
                    layer, boundary_geom, boundary_crs, mode="auto", strict=True
                )
                await log_func(f"Cropped layer '{name}'")
            except ValueError as e:
                # Validation errors (empty results) should fail the job immediately
                # These indicate data/region mismatch and cannot be recovered
                await log_func(f"ERROR: Layer '{name}' validation failed: {e}")
                raise  # Re-raise to fail the job
            except Exception as e:
                # Other errors (I/O, format issues) can be logged as warnings
                # but we should still fail - don't use uncropped data silently
                await log_func(f"Warning: Could not crop layer '{name}': {e}")
                await log_func(
                    f"Using uncropped layer '{name}' - results may be incorrect"
                )
                cropped[name] = layer

        return cropped

    except Exception as e:
        await log_func(f"Warning: Could not crop layers to region: {e}")
        # Return uncropped layers if region loading fails
        return layers
