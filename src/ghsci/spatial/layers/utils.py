from __future__ import annotations

import logging
from typing import Any, Dict, Mapping, Optional, Tuple

from .core import Layer

logger = logging.getLogger(__name__)


def detect_kind(obj: Any) -> str:
    """Best-effort detection of layer kind from native object type.

    Returns one of: "vector" | "raster" | "network" | "table" | "generic".
    """
    # import locally to avoid hard deps at import time
    try:
        import geopandas as gpd  # type: ignore

        if isinstance(obj, gpd.GeoDataFrame):
            return "vector"
    except Exception:
        pass
    try:
        import xarray as xr  # type: ignore

        if isinstance(obj, xr.DataArray):
            return "raster"
    except Exception:
        pass
    try:
        import networkx as nx  # type: ignore

        if isinstance(obj, nx.Graph):
            return "network"
    except Exception:
        pass
    try:
        import pyarrow as pa  # type: ignore

        if isinstance(obj, pa.Table):
            return "table"
    except Exception:
        pass
    return "generic"


def get_crs(layer: Layer) -> Optional[str]:
    """Extract CRS string from a Layer's native payload when available."""
    data = layer.data
    try:
        import geopandas as gpd  # type: ignore

        if isinstance(data, gpd.GeoDataFrame):
            return str(data.crs) if data.crs is not None else None
    except Exception:
        pass
    try:
        import xarray as xr  # type: ignore

        if isinstance(data, xr.DataArray) and hasattr(data, "rio"):
            crs = getattr(data.rio, "crs", None)
            return str(crs) if crs is not None else None
    except Exception:
        pass
    try:
        import networkx as nx  # type: ignore

        if isinstance(data, nx.Graph):
            crs = data.graph.get("crs")
            return str(crs) if crs is not None else None
    except Exception:
        pass
    return layer.metadata.get("crs")


def get_bounds(layer: Layer) -> Optional[Tuple[float, float, float, float]]:
    """Extract (minx, miny, maxx, maxy) from a Layer when available."""
    data = layer.data
    try:
        import geopandas as gpd  # type: ignore

        if isinstance(data, gpd.GeoDataFrame) and not data.empty:
            tb = data.total_bounds
            return float(tb[0]), float(tb[1]), float(tb[2]), float(tb[3])
    except Exception:
        pass
    try:
        import numpy as np  # type: ignore
        import xarray as xr  # type: ignore

        if isinstance(data, xr.DataArray):
            if (
                "x" in data.coords
                and "y" in data.coords
                and data.sizes.get("x")
                and data.sizes.get("y")
            ):
                minx = float(np.nanmin(data.x.values))
                maxx = float(np.nanmax(data.x.values))
                miny = float(np.nanmin(data.y.values))
                maxy = float(np.nanmax(data.y.values))
                return (minx, miny, maxx, maxy)
    except Exception:
        pass
    try:
        import networkx as nx  # type: ignore

        if isinstance(data, nx.Graph):
            xs = []
            ys = []
            for _, d in data.nodes(data=True):
                x = d.get("x")
                y = d.get("y")
                if x is not None and y is not None:
                    xs.append(float(x))
                    ys.append(float(y))
            if xs and ys:
                return (min(xs), min(ys), max(xs), max(ys))
    except Exception:
        pass
    return None


def derive_extent(
    layers: Mapping[str, Layer], strategy: str = "union"
) -> Tuple[Tuple[float, float, float, float], str]:
    """Derive a common extent (bbox, crs) from multiple layers.

    - strategy: "union" or "intersect"
    - Requires all usable spatial layers to share the same CRS
    """
    if strategy not in ("union", "intersect"):
        raise ValueError("extent_strategy must be 'union' or 'intersect'")

    candidates: list[Tuple[Tuple[float, float, float, float], str]] = []
    for obj in layers.values():
        b = get_bounds(obj)
        c = get_crs(obj)
        if b is not None and c is not None:
            candidates.append((b, str(c)))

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


__all__ = [
    "detect_kind",
    "get_crs",
    "get_bounds",
    "derive_extent",
]


def describe(layer: Layer) -> Dict[str, Any]:
    """Return a concise summary for logging/trace."""
    summary: Dict[str, Any] = {
        "kind": layer.kind,
        "name": layer.name,
    }
    crs = get_crs(layer)
    if crs:
        summary["crs"] = str(crs)
    bbox = get_bounds(layer)
    if bbox:
        summary["bounds"] = tuple(round(float(v), 6) for v in bbox)

    data = layer.data
    try:
        import geopandas as gpd  # type: ignore

        if isinstance(data, gpd.GeoDataFrame):
            summary.update(
                {
                    "rows": int(len(data)),
                    "geometry_types": sorted(
                        list(map(str, set(getattr(data, "geom_type", []))))
                    ),
                }
            )
            return summary
    except Exception:
        pass
    try:
        import xarray as xr  # type: ignore

        if isinstance(data, xr.DataArray):
            summary.update(
                {
                    "shape": tuple(int(s) for s in data.shape),
                    "dtype": str(data.dtype),
                    "nodata": data.rio.nodata if hasattr(data, "rio") else None,
                }
            )
            return summary
    except Exception:
        pass
    try:
        import networkx as nx  # type: ignore

        if isinstance(data, nx.Graph):
            summary.update(
                {
                    "nodes": int(data.number_of_nodes()),
                    "edges": int(data.number_of_edges()),
                    "directed": bool(data.is_directed()),
                }
            )
            return summary
    except Exception:
        pass
    # Fallback
    summary["type"] = type(data).__name__
    return summary
