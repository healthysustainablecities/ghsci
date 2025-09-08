from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

import geopandas as gpd  # type: ignore

from .core import Layer
from .factory import as_layer
from .interop import embed_metadata
from .metadata import get_layer_metadata

logger = logging.getLogger(__name__)


def _inject_parquet_schema_metadata(
    parquet_path: Path, payload: Dict[str, Any]
) -> None:
    """Append custom kv metadata to an existing Parquet file schema.

    - Keeps existing metadata (e.g., GeoParquet 'geo' block) intact
    - Adds/updates 'ghsci:metadata' key with JSON payload
    """
    try:
        import pyarrow.parquet as pq  # type: ignore
    except ImportError as e:
        logger.warning(
            f"pyarrow not available; cannot inject schema metadata into {parquet_path}: {e}"
        )
        return

    try:
        table = pq.read_table(parquet_path)
        existing = dict(table.schema.metadata or {})
        existing[b"ghsci:metadata"] = json.dumps(payload).encode("utf-8")
        table2 = table.replace_schema_metadata(existing)
        # Overwrite in place
        pq.write_table(table2, parquet_path)
    except Exception as e:
        logger.warning(f"Failed to inject schema metadata into {parquet_path}: {e}")


def _write_sidecar(
    base_path: Path, metadata: Dict[str, Any], *, sidecar_name: Optional[str] = None
) -> None:
    """Write metadata to a sidecar JSON file next to the data file.

    Logs a warning on failure; does not raise.
    """
    path = Path(sidecar_name) if sidecar_name else base_path.with_suffix(".json")
    try:
        path.write_text(json.dumps(metadata, indent=2))
    except OSError as e:
        logger.warning(f"Failed to write sidecar {path}: {e}")


def _read_sidecar(base_path: Path) -> Dict[str, Any]:
    """Read sidecar JSON if present; return {} on absence or parse failure.

    Logs in debug level on read/parse errors.
    """
    path = base_path.with_suffix(".json")
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text()) or {}
    except (OSError, json.JSONDecodeError) as e:
        logger.debug(f"Failed to read sidecar {path}: {e}")
        return {}


def save_layer(
    layer: Layer[Any],
    path: str | Path,
    *,
    format: Optional[str] = None,
    embed_policy: str = "standard",
    write_sidecar: bool = False,
    sidecar_name: Optional[str] = None,
) -> Path:
    """Save a Layer to disk, embedding metadata for interop and writing schema kv where possible.

    - Vector: GeoParquet with extra schema kv key 'ghsci:metadata'
    - Raster: GeoTIFF/NetCDF; attrs are carried through by rioxarray/xarray
    - Network: GraphML via OSMnx; graph attributes preserved
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    data = embed_metadata(layer, policy=embed_policy)

    # Determine format by extension when not specified
    fmt = (format or path.suffix.lower().lstrip(".")).lower()

    if fmt in {"parquet"} and isinstance(data, gpd.GeoDataFrame):
        data.to_parquet(path)
        # Add our own metadata kv alongside GeoParquet metadata
        _inject_parquet_schema_metadata(
            path, {"layer": layer.metadata, "kind": layer.kind, "name": layer.name}
        )
        # Optional sidecar metadata
        if write_sidecar:
            _write_sidecar(Path(str(path)), layer.metadata, sidecar_name=sidecar_name)
        return path

    if fmt in {"tif", "tiff", "geotiff", "nc", "netcdf"}:
        try:
            import xarray as xr  # type: ignore
        except ImportError as e:
            raise ImportError(
                "xarray is required for saving raster layers. Install with 'pip install xarray rioxarray'"
            ) from e
        if isinstance(data, xr.DataArray):
            # Decide by extension
            if fmt in {"tif", "tiff", "geotiff"}:
                try:
                    data.rio.to_raster(str(path))
                except Exception as e:
                    raise RuntimeError(f"Failed to write GeoTIFF: {e}")
            else:
                data.to_netcdf(str(path))
            # Optional sidecar metadata
            if write_sidecar:
                _write_sidecar(
                    Path(str(path)), layer.metadata, sidecar_name=sidecar_name
                )
            return path

    if fmt in {"graphml"}:
        try:
            import networkx as nx  # type: ignore
            import osmnx as ox  # type: ignore

            if isinstance(data, nx.Graph):
                ox.save_graphml(data, str(path))
                # Optional sidecar metadata
                if write_sidecar:
                    _write_sidecar(
                        Path(str(path)), layer.metadata, sidecar_name=sidecar_name
                    )
                return path
        except Exception as e:
            raise RuntimeError(f"Failed to write GraphML: {e}")

    raise ValueError(
        f"Unsupported format or data type for save_layer: fmt={fmt}, type={type(data)}"
    )


def load_layer(
    path: str | Path,
    *,
    kind: Optional[str] = None,
    schema: Optional[str] = None,
    name: Optional[str] = None,
) -> Layer[Any]:
    """Load a dataset from disk and return a Layer.

    Attempts to read embedded metadata when available, otherwise falls back to
    existing raw metadata extractors.
    """
    path = Path(path)
    ext = path.suffix.lower()

    # Vector GeoParquet
    if ext == ".parquet":
        # Try to extract our schema kv then load via geopandas
        meta: Dict[str, Any] = {}

        import pyarrow.parquet as pq  # type: ignore

        table = pq.read_table(path)
        if table.schema.metadata and b"ghsci:metadata" in table.schema.metadata:
            meta_blob = table.schema.metadata[b"ghsci:metadata"].decode("utf-8")
            meta = json.loads(meta_blob) or {}
            # If payload nested under 'layer', lift it
            meta = meta.get("layer", meta)

        # Sidecar JSON (wins on conflicts)
        sidecar = _read_sidecar(Path(str(path)))
        if sidecar:
            sidecar_meta = sidecar.get("layer", sidecar)
            meta = {**meta, **sidecar_meta}

        gdf = gpd.read_parquet(path)
        if not meta:
            meta = get_layer_metadata(gdf)
        return as_layer(
            gdf,
            metadata=(meta or None),
            kind=(kind or "vector"),
            schema=schema,
            name=name,
        )

    # Raster GeoTIFF / NetCDF
    if ext in {".tif", ".tiff", ".geotiff", ".nc"}:
        try:
            import xarray as xr  # type: ignore

            if ext in {".nc"}:
                ds = xr.open_dataset(path)
                # pick first variable to form a DataArray
                var = next(iter(ds.data_vars))
                da = ds[var]
            else:
                da = xr.open_dataarray(path)
        except Exception:
            # Fallback try rioxarray
            try:
                import rioxarray  # type: ignore
            except ImportError as e:
                logger.error(
                    "rioxarray required to read GeoTIFF. Install with 'pip install rioxarray'"
                )
                raise
            da = rioxarray.open_rasterio(path)
        meta = get_layer_metadata(da)
        # Sidecar JSON (wins on conflicts)
        sidecar = _read_sidecar(Path(str(path)))
        if sidecar:
            sidecar_meta = sidecar.get("layer", sidecar)
            meta = {**(meta or {}), **sidecar_meta}
        return as_layer(
            da,
            metadata=(meta or None),
            kind=(kind or "raster"),
            schema=schema,
            name=name,
        )

    # Network GraphML
    if ext == ".graphml":
        try:
            import osmnx as ox  # type: ignore

            G = ox.load_graphml(path)
        except Exception as e:
            raise RuntimeError(f"Failed to read GraphML: {e}")
        meta = get_layer_metadata(G)
        # Sidecar JSON (wins on conflicts)
        sidecar = _read_sidecar(Path(str(path)))
        if sidecar:
            sidecar_meta = sidecar.get("layer", sidecar)
            meta = {**(meta or {}), **sidecar_meta}
        return as_layer(
            G,
            metadata=(meta or None),
            kind=(kind or "network"),
            schema=schema,
            name=name,
        )

    raise ValueError(f"Unsupported file type for load_layer: {ext}")


__all__ = ["save_layer", "load_layer"]
