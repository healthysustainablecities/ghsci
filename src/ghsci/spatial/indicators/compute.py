"""Compute one indicator by id, handling boundary normalization, caching, and result assembly."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Dict, List, Mapping, Optional, Tuple

import geopandas as gpd
import networkx as nx
import numpy as np
import xarray as xr

from ghsci.caching.core import cache as global_cache
from ghsci.caching.core import cache_key as make_cache_key
from ghsci.settings import settings as global_settings
from ghsci.spatial.layers.metadata import get_layer_metadata
from ghsci.spatial.utils.crs_validation import (
    log_crs_summary,
    validate_and_normalize_crs,
)
from ghsci.spatial.utils.geometry import normalize_boundary_to_wgs84

from .registry import get_indicator, instantiate_indicator
from .result import IndicatorResult

logger = logging.getLogger(__name__)


def compute_indicator(
    indicator_id: str,
    *,
    layers: Optional[Dict[str, Any]] = None,
    overrides: Optional[Mapping[str, Any]] = None,
    **kwargs: Any,
):
    """Instantiate and run an indicator by id."""

    spec = get_indicator(indicator_id)
    instance = instantiate_indicator(indicator_id, overrides)

    layers = layers or {}

    required = spec.metadata.layers or []
    missing = [name for name in required if name not in layers]
    if missing:
        raise ValueError(f"Missing required layers for '{indicator_id}': {missing}")

    # Validate and normalize CRS for all layers
    logger.info(f"Validating CRS for indicator '{indicator_id}'")
    log_crs_summary(layers)

    # Get target CRS from parameters if specified
    target_crs = None
    if isinstance(spec.metadata.parameters, dict):
        target_crs = spec.metadata.parameters.get("processing_crs")

    # Validate and normalize layers to consistent CRS
    try:
        normalized_layers, final_crs = validate_and_normalize_crs(
            layers,
            target_crs=target_crs,
            strict=True,  # Strict mode ensures all layers have consistent CRS
        )
        layers = normalized_layers
        logger.info(f"All layers normalized to CRS: {final_crs}")
    except Exception as e:
        logger.error(f"CRS validation failed for indicator '{indicator_id}': {e}")
        raise ValueError(f"CRS validation failed: {e}") from e

    # Determine extent: explicit boundary kwargs take precedence; otherwise derive from layers
    extent_strategy: str = kwargs.pop("extent_strategy", "union")
    has_explicit_boundary = any(
        kwargs.get(k) is not None for k in ("geometry", "place", "region", "bounds")
    )

    if has_explicit_boundary:
        # Normalize provided boundary to WGS84 for consistent caching/metadata
        boundary = normalize_boundary_to_wgs84(**kwargs)
        requested_place = kwargs.get("place")
    else:
        # Derive extent from layers (no data reprojection). Normalize the extent polygon to WGS84 only.
        derived_bbox, derived_crs = _derive_extent_from_layers(
            layers or {}, extent_strategy
        )
        boundary = normalize_boundary_to_wgs84(bounds=derived_bbox, crs=derived_crs)
        requested_place = None

    # Unified fields from boundary
    bbox_for_cache = boundary.bounds_wgs84
    requested_bbox = boundary.bounds
    requested_bbox_crs = boundary.crs
    # Geometry digest from WGS84 WKT (deterministic)
    geom_digest = hashlib.sha1(boundary.geometry_wgs84.wkt.encode("utf-8")).hexdigest()[
        :12
    ]

    # Compute
    start = time.time()
    payload = instance.compute(layers, **kwargs)

    # Build standardized result
    params_effective = instance.parameters
    produced = datetime.now(UTC).isoformat(timespec="seconds")

    # Collect per-layer metadata without mutating the input layers
    layers_metadata: Dict[str, Any] = {}
    try:
        for lname, lobj in (layers or {}).items():
            meta = get_layer_metadata(lobj)
            if meta:
                layers_metadata[lname] = meta
    except Exception:
        pass

    result = IndicatorResult(
        id=spec.metadata.id,
        name=spec.metadata.name,
        version=spec.metadata.version,
        units=spec.metadata.units,
        processing_crs=(
            params_effective.get("processing_crs")
            if isinstance(params_effective, Mapping)
            else None
        ),
        requested_bbox=requested_bbox,
        requested_bbox_crs=requested_bbox_crs,
        requested_place=requested_place,
        parameters=params_effective,
        produced_at=produced,
        payload=payload,
        layers=layers_metadata or None,
    )
    return result


def _derive_extent_from_layers(
    layers: Dict[str, Any],
    strategy: str = "union",
) -> Tuple[Tuple[float, float, float, float], str]:
    """Derive extent (bbox, crs) from layers without reprojection.

    Supports GeoDataFrame, xarray.DataArray, and networkx.Graph. All usable layers
    must share the same non-null CRS.
    """
    if strategy not in ("union", "intersect"):
        raise ValueError("extent_strategy must be 'union' or 'intersect'")

    # Gather (bbox, crs) pairs
    candidates: List[Tuple[Tuple[float, float, float, float], str]] = [
        res
        for obj in (layers or {}).values()
        if (res := _try_get_bbox_and_crs(obj)) is not None
    ]

    if not candidates:
        raise ValueError(
            "Cannot derive extent from layers: no usable spatial layers with CRS"
        )

    crs_values = {crs for _, crs in candidates}
    if len(crs_values) != 1:
        raise ValueError(
            f"Cannot derive extent: layers have differing CRS {sorted(crs_values)}. "
            "Provide an explicit boundary or ensure consistent layer CRS."
        )
    common_crs = next(iter(crs_values))

    bboxes = [bbox for (bbox, _crs) in candidates]
    xs_min = [bb[0] for bb in bboxes]
    ys_min = [bb[1] for bb in bboxes]
    xs_max = [bb[2] for bb in bboxes]
    ys_max = [bb[3] for bb in bboxes]

    if strategy == "union":
        union_bbox = (min(xs_min), min(ys_min), max(xs_max), max(ys_max))
        return union_bbox, common_crs
    else:
        inter_bbox = (max(xs_min), max(ys_min), min(xs_max), min(ys_max))
        if inter_bbox[0] >= inter_bbox[2] or inter_bbox[1] >= inter_bbox[3]:
            raise ValueError("Empty extent from intersection strategy")
        return inter_bbox, common_crs


def _try_get_bbox_and_crs(
    obj: Any,
) -> Optional[Tuple[Tuple[float, float, float, float], str]]:
    """Extract (bbox, crs) from common spatial layer types; return None if unsupported."""
    # GeoPandas GeoDataFrame
    if gpd is not None and isinstance(obj, gpd.GeoDataFrame):
        crs = getattr(obj, "crs", None)
        if crs and not obj.empty:
            tb = obj.total_bounds
            return (float(tb[0]), float(tb[1]), float(tb[2]), float(tb[3])), str(crs)

    # xarray.DataArray
    if (
        xr is not None
        and isinstance(obj, xr.DataArray)
        and hasattr(obj, "rio")
        and getattr(obj.rio, "crs", None) is not None
    ):
        if (
            "x" in obj.coords
            and "y" in obj.coords
            and obj.sizes.get("x")
            and obj.sizes.get("y")
        ):
            minx = float(np.nanmin(obj.x.values))
            maxx = float(np.nanmax(obj.x.values))
            miny = float(np.nanmin(obj.y.values))
            maxy = float(np.nanmax(obj.y.values))
            return (minx, miny, maxx, maxy), str(obj.rio.crs)

    # networkx.Graph
    if (
        nx is not None
        and isinstance(obj, nx.Graph)
        and obj.graph.get("crs") is not None
    ):
        xs: List[float] = []
        ys: List[float] = []
        for _, data in obj.nodes(data=True):
            x = data.get("x")
            y = data.get("y")
            if x is not None and y is not None:
                xs.append(float(x))
                ys.append(float(y))
        if xs and ys:
            return (min(xs), min(ys), max(xs), max(ys)), str(obj.graph["crs"])

    return None
