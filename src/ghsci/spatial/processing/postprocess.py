"""Layer postprocessing: CRS transformation and cropping.

Provides a two-stage pipeline for spatial layers:
1) Normalize/transform all layers to a target CRS
2) Crop layers to a region boundary (also in target CRS)

The module offloads CPU-bound spatial operations to threads to avoid blocking
the event loop in async contexts. Logging callbacks are synchronous for
simplicity and predictability.
"""

from __future__ import annotations

import asyncio
import logging
import traceback
from typing import Any, Callable, Literal

from pyproj import CRS

from ghsci.spatial.region.RegionFactory import RegionFactory
from ghsci.spatial.utils.crop import crop_layer_to_boundary
from ghsci.spatial.utils.crs_validation import _normalize_layer_crs

logger = logging.getLogger(__name__)


LogLevel = Literal["debug", "info", "warning", "error"]
LogFn = Callable[[str, LogLevel], None]


def _crs_equal(a: Any, b: Any) -> bool:
    """Robust CRS equality check using pyproj.CRS.

    Falls back to string comparison if CRS parsing fails.
    """
    try:
        return CRS.from_user_input(a) == CRS.from_user_input(b)
    except Exception:
        return str(a) == str(b)


def _default_log(msg: str, level: LogLevel = "info") -> None:
    """Default synchronous logger that writes to the module logger by level."""
    if level == "debug":
        logger.debug(msg)
    elif level == "warning":
        logger.warning(msg)
    elif level == "error":
        logger.error(msg)
    else:
        logger.info(msg)


async def postprocess_layers(
    layers: dict[str, Any],
    target_crs: str,
    region_config: Any,
    log_func: LogFn | None = None,
    *,
    fail_on_any_crop_error: bool = True,
    fail_on_transform_error: bool = False,
) -> dict[str, Any]:
    """
    Postprocess layers: validate/transform CRS and crop to region.

    Args:
        layers: Dictionary of layer name -> layer object.
        target_crs: Target CRS to transform all layers to.
        region_config: Region configuration (e.g., Pydantic model with ``model_dump``).
        log_func: Optional synchronous logging function ``(msg, level)`` where ``level`` is
            one of ``{"debug","info","warning","error"}``.
        fail_on_any_crop_error: If True, fail the job on any crop error.
        fail_on_transform_error: If True, fail the job if any layer fails to
            transform to ``target_crs``.

    Returns:
        Dictionary of postprocessed layers.

    Raises:
        ValueError: Raised when a crop operation results in empty data or other
            validation error conditions.
        Exception: Propagated if ``fail_on_any_crop_error`` is True and a crop
            error occurs, or if ``fail_on_transform_error`` is True and a layer
            fails to transform.
    """

    log: LogFn = log_func or _default_log

    # Step 1: Validate and transform CRS
    log("Validating and transforming CRS for all layers", "info")
    layers = await _validate(
        layers, target_crs, log, fail_on_transform_error=fail_on_transform_error
    )
    log(f"All layers transformed to CRS: {target_crs}", "info")

    # Step 2: Crop to region
    log("Cropping layers to region boundary", "info")
    layers = await _crop(
        layers,
        region_config,
        target_crs,
        log,
        fail_on_any_crop_error=fail_on_any_crop_error,
    )
    log(f"Successfully postprocessed {len(layers)} layers", "info")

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
    layers: dict[str, Any],
    target_crs: str,
    log_func: LogFn,
    *,
    fail_on_transform_error: bool = False,
) -> dict[str, Any]:
    """
    Validate and transform all layers to target CRS.

    Args:
        layers: Dictionary of layer name -> layer object
        target_crs: Target CRS
        log_func: Async-aware logging function ``(msg, level)``
        fail_on_transform_error: If True, raise on transform failure. If False,
            keep original layer and log a warning.

    Returns:
        Dictionary of transformed layers
    """
    transformed = {}
    for name, layer in layers.items():
        try:
            transformed[name] = await asyncio.to_thread(
                _transform, layer, target_crs, name
            )
            log_func(f"Transformed layer '{name}' to {target_crs}", "info")
        except Exception as e:
            exc_type = type(e).__name__
            tb = traceback.format_exc()
            level: LogLevel = "error" if fail_on_transform_error else "warning"
            log_func(
                (
                    f"Failed to transform layer '{name}' to target CRS '{target_crs}'.\n"
                    f"Exception: {exc_type}: {e}\n"
                    f"Traceback:\n{tb}"
                ),
                level,
            )
            if fail_on_transform_error:
                raise
            transformed[name] = layer

    return transformed


async def _crop(
    layers: dict[str, Any],
    region_config: Any,
    target_crs: str,
    log_func: LogFn,
    *,
    fail_on_any_crop_error: bool = True,
) -> dict[str, Any]:
    """
    Crop all layers to region boundary.

    Args:
        layers: Dictionary of layer name -> layer object
        region_config: Region configuration (Pydantic model)
        target_crs: Target CRS (layers are already in this CRS)
        log_func: Async-aware logging function ``(msg, level)``
        fail_on_any_crop_error: If True, fail on any crop error (not only
            validation errors). If False, return uncropped layer on non-validation
            errors and log a warning.

    Returns:
        Dictionary of cropped layers
    """
    try:
        # Load region using RegionFactory
        region_dict = region_config.model_dump()
        # NOTE: pass base_dir if relative region.file paths must be supported here.
        # In deterministic job execution, prefer absolute paths or use run_context to resolve.
        region = RegionFactory.from_settings(region_dict)

        log_func(f"Loaded region boundary: {region.name} (CRS: {region.crs})", "info")

        # Transform region to target CRS if needed
        if not _crs_equal(region.crs, target_crs):
            log_func(f"Transforming region from {region.crs} to {target_crs}", "info")
            region = region.to_crs(target_crs)

        boundary_geom = region.geometry
        boundary_crs = region.crs

        # Crop each layer
        cropped = {}
        for name, layer in layers.items():
            try:
                cropped[name] = await asyncio.to_thread(
                    crop_layer_to_boundary,
                    layer,
                    boundary_geom,
                    boundary_crs,
                    mode="auto",
                    strict=True,
                )
                log_func(f"Cropped layer '{name}'", "info")
            except ValueError as e:
                # Validation errors (empty results) should fail the job immediately
                # These indicate data/region mismatch and cannot be recovered
                log_func(
                    (
                        f"Crop validation failed for layer '{name}' in region '{getattr(region, 'name', 'unknown')}'. "
                        f"Context: target_crs={target_crs}, region_crs={boundary_crs}. Error: {e}"
                    ),
                    "error",
                )
                raise  # Re-raise to fail the job
            except Exception as e:
                # Other errors (I/O, format issues)
                level: LogLevel = "error" if fail_on_any_crop_error else "warning"
                log_func(
                    (
                        f"Could not crop layer '{name}' for region '{getattr(region, 'name', 'unknown')}'. "
                        f"Context: target_crs={target_crs}, region_crs={boundary_crs}. Error: {e}"
                    ),
                    level,
                )
                if fail_on_any_crop_error:
                    raise
                log_func(
                    f"Using uncropped layer '{name}' - results may be incorrect",
                    "warning",
                )
                cropped[name] = layer

        return cropped

    except ValueError as e:
        # Re-raise validation errors - these indicate data/region mismatch
        # and the job must fail
        log_func(
            (
                f"Region-level validation failed during cropping. Context: target_crs={target_crs}. Error: {e}"
            ),
            "error",
        )
        raise
    except Exception as e:
        # Only catch non-validation errors (region loading, I/O, etc.)
        log_func(
            (
                f"Could not crop layers to region. Context: target_crs={target_crs}. Error: {e}"
            ),
            "warning",
        )
        # Return uncropped layers if region loading fails
        return layers
