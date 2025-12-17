from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from ghsci.api.models import OutputArtifact
from ghsci.cache.artifacts import load_geodataframe_from_geoparquet

logger = logging.getLogger(__name__)


def _find_path(outputs: List[OutputArtifact], *, formats: set[str]) -> Optional[str]:
    for a in outputs or []:
        fmt = str(getattr(a, "format", "") or "")
        if fmt in formats:
            p = str(getattr(a, "path", "") or "")
            return p or None
    return None


def load_computed_object(
    *, outputs: List[OutputArtifact], pointer: Optional[dict] = None
) -> Any:
    """
    Load an in-memory object suitable for `_computed` from an artifact record.

    Stage 1 supported forms (best-effort):
    - pointer: {"format":"geoparquet","path":"/.../data.parquet"} or equivalent
    - outputs contains a parquet (GeoDataFrame) or json (dict/list)
    """
    if pointer and isinstance(pointer, dict):
        fmt = pointer.get("format")
        if fmt == "geoparquet":
            return load_geodataframe_from_geoparquet(pointer)

    # Try GeoDataFrame from parquet output
    parquet_path = _find_path(outputs, formats={"parquet", "edges_parquet"})
    if parquet_path:
        try:
            import geopandas as gpd  # type: ignore

            return gpd.read_parquet(parquet_path)
        except Exception as e:
            logger.warning("Failed to load parquet artifact %s: %s", parquet_path, e)

    # Try JSON
    json_path = _find_path(outputs, formats={"json"})
    if json_path:
        try:
            with open(json_path, "r") as f:
                return json.load(f)
        except Exception as e:
            logger.warning("Failed to load json artifact %s: %s", json_path, e)

    # Try raster (optional)
    tif_path = _find_path(outputs, formats={"geotiff"})
    if tif_path:
        try:
            import rioxarray  # type: ignore

            return rioxarray.open_rasterio(tif_path)
        except Exception:
            pass

    raise ValueError("Unsupported artifact format for computed object")


def materialize_outputs(
    *, outputs: List[OutputArtifact], dest_dir: Path, overwrite: bool = True
) -> List[OutputArtifact]:
    """
    Copy artifact outputs into a job-specific directory.

    Returns a new outputs mapping pointing to the materialized paths.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    new_outputs: List[OutputArtifact] = []

    for a in outputs or []:
        src = str(getattr(a, "path", "") or "")
        if not src:
            continue
        src_path = Path(src)
        if not src_path.exists():
            continue
        dst_path = dest_dir / src_path.name
        if dst_path.exists() and not overwrite:
            new_outputs.append(a.model_copy(update={"path": str(dst_path)}))
            continue
        shutil.copy2(src_path, dst_path)
        new_outputs.append(a.model_copy(update={"path": str(dst_path)}))

    if not new_outputs:
        raise RuntimeError("No artifact outputs could be materialized")

    return new_outputs
