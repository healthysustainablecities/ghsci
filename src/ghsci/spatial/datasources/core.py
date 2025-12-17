import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from .filters import apply_all_filters
from .loaders import LOADERS

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


def detect_format(path: str) -> str:
    """
    Detect the format key from a file path or identifier.
    """
    path_obj = Path(path)

    # Handle multiple extensions (e.g., .pkl.gz)
    suffixes = path_obj.suffixes
    if len(suffixes) >= 2:
        # Check for compressed pickle patterns
        if suffixes[-2].lower() in [".pkl", ".pickle"] and suffixes[-1].lower() in [
            ".gz",
            ".bz2",
            ".xz",
        ]:
            return "pickle"

    # Single extension detection
    suffix = path_obj.suffix.lower()
    if not suffix:
        return "osmnx_graph"

    mapping = {
        ".pbf": "pbf",
        ".geojson": "geojson",
        ".json": "geojson",
        ".shp": "shapefile",
        ".gpkg": "geopackage",
        ".parquet": "geoparquet",
        ".csv": "csv",
        ".xlsx": "excel",
        ".xls": "excel",
        ".tif": "raster",
        ".tiff": "raster",
        ".pkl": "pickle",
        ".pickle": "pickle",
        ".joblib": "joblib",
        ".graphml": "graphml",
    }
    return mapping.get(suffix, "unknown")


def validate_params(path: str, fmt: str) -> None:
    """
    Validate that path is non-empty and format is supported.
    For file-based formats, also ensure the file exists.
    """
    if not isinstance(path, str) or not path:
        raise ValueError("`path` must be a non-empty string")
    if fmt not in LOADERS:
        raise ValueError(
            f"Unsupported format '{fmt}'. Options: {', '.join(LOADERS.keys())}"
        )
    if fmt not in ("osmnx_graph", "osmnx_features", "graphml"):
        if not Path(path).exists():
            raise FileNotFoundError(f"File not found: {path}")


def load(
    path: Union[str, Dict[str, Any]],
    format: Optional[str] = None,
    output_format: Optional[str] = None,
    crs: Optional[str] = None,
    bounds: Optional[List[float]] = None,
    tags: Optional[Dict[str, Any]] = None,
    query: Optional[str] = None,
    **kwargs: Any,
) -> Any:
    """
    Unified loader that dispatches to the correct backend and applies filters.
    Parameters can be provided directly or via a config dict:
      load({ 'path': ..., 'format': ..., 'tags': ..., ... })
    """
    # Support dict-style config
    if isinstance(path, dict):
        config = path.copy()
        path = config.pop("path")
        format = config.pop("format", format)
        output_format = config.pop("output_format", output_format)
        crs = config.pop("crs", crs)
        bounds = config.pop("bounds", bounds)
        tags = config.pop("tags", tags)
        query = config.pop("query", query)
        kwargs.update(config)

    fmt = format or detect_format(path)
    validate_params(path, fmt)

    # Build loader keyword arguments
    loader_kwargs: Dict[str, Any] = {}
    if output_format is not None:
        loader_kwargs["output_format"] = output_format
    if tags is not None:
        loader_kwargs["tags"] = tags
    if bounds is not None:
        loader_kwargs["bounds"] = tuple(bounds)
    if crs is not None:
        loader_kwargs["crs"] = crs
    loader_kwargs.update(kwargs)

    try:
        # OSMnx loaders are boundary-based and accept keyword-only args; treat `path` as `place`
        if fmt in ("osmnx_graph", "osmnx_features"):
            data = LOADERS[fmt](place=path, **loader_kwargs)
        else:
            data = LOADERS[fmt](path, **loader_kwargs)
        logger.info(f"Loaded '{path}' as {fmt}")

        # Apply query filters when requested (not for binary formats or network graphs)
        if query and fmt not in ("pbf", "geoparquet", "raster", "graphml"):
            data = apply_all_filters(data, {"query": query})

        # Ensure CRS transform if needed (only if not already handled by loader)
        # Skip if loader already handled CRS transformation or if already in target CRS
        if crs and hasattr(data, "to_crs") and "crs" not in loader_kwargs:
            # Check if CRS transformation is actually needed
            current_crs = getattr(data, "crs", None)
            if current_crs is not None and str(current_crs) != str(crs):
                data = data.to_crs(crs)

        return data
    except Exception as e:
        logger.error(f"Error loading '{path}': {e}")
        raise
