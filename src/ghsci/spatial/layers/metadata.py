from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Dict, Mapping, Optional

STANDARD_KEYS = {
    "source",
    "dataset_version",
    "year",
    "resolution",
    "source_url",
    "license",
    "parameters",
    "crs",
    "created_at",
}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def attach_layer_metadata(layer: Any, metadata: Mapping[str, Any]) -> Any:
    """Attach standardized metadata to common spatial layer types.

    Supports:
    - xarray.DataArray: stored in .attrs
    - geopandas.GeoDataFrame: stored in .attrs
    - networkx.Graph: stored in G.graph['metadata']
    Other objects: best-effort by setting `.attrs` if it exists.
    """
    # Ensure created_at exists
    if "created_at" not in metadata:
        try:
            metadata = {**metadata, "created_at": _now_iso()}
        except Exception:
            pass

    # xarray
    try:
        import xarray as xr  # type: ignore

        if isinstance(layer, xr.DataArray):
            layer.attrs.update(metadata)
            return layer
    except ImportError:
        logging.debug("xarray not available; skipping DataArray metadata attachment")
    except Exception as e:
        logging.warning(f"Failed to attach metadata to xarray.DataArray: {e}")

    # geopandas
    try:
        import geopandas as gpd  # type: ignore

        if isinstance(layer, gpd.GeoDataFrame):
            # pandas supports .attrs (dict-like)
            try:
                layer.attrs.update(metadata)
            except Exception:
                layer.attrs = dict(metadata)
            return layer
    except ImportError:
        logging.debug(
            "geopandas not available; skipping GeoDataFrame metadata attachment"
        )
    except Exception as e:
        logging.warning(f"Failed to attach metadata to GeoDataFrame: {e}")

    # networkx graph
    try:
        import networkx as nx  # type: ignore

        if isinstance(layer, nx.Graph):
            meta = dict(layer.graph.get("metadata", {}))
            meta.update(metadata)
            layer.graph["metadata"] = meta
            return layer
    except ImportError:
        logging.debug("networkx not available; skipping Graph metadata attachment")
    except Exception as e:
        logging.warning(f"Failed to attach metadata to networkx.Graph: {e}")

    # pyarrow.Table / GeoArrow: store JSON under schema metadata key 'ghsci:metadata'
    try:
        import json as _json

        import pyarrow as pa  # type: ignore

        if isinstance(layer, pa.Table):
            # Merge existing schema kv metadata
            existing = dict(layer.schema.metadata or {})
            existing[b"ghsci:metadata"] = _json.dumps(dict(metadata)).encode("utf-8")
            return layer.replace_schema_metadata(existing)
    except ImportError:
        logging.debug("pyarrow not available; skipping Table metadata attachment")
    except Exception as e:
        logging.warning(f"Failed to attach metadata to pyarrow.Table: {e}")

    # Best-effort generic .attrs
    try:
        attrs = getattr(layer, "attrs", None)
        if isinstance(attrs, dict):
            attrs.update(metadata)
        else:
            setattr(layer, "attrs", dict(metadata))
    except Exception as e:
        logging.warning(f"Failed to attach metadata using generic .attrs: {e}")
    return layer


def get_layer_metadata(layer: Any) -> Dict[str, Any]:
    """Extract standardized metadata from a layer if available.

    Returns a filtered dict including only STANDARD_KEYS when present.
    """
    payload: Dict[str, Any] = {}

    # xarray
    try:
        import xarray as xr  # type: ignore

        if isinstance(layer, xr.DataArray):
            payload = dict(getattr(layer, "attrs", {}) or {})
    except ImportError:
        logging.debug("xarray not available; skipping DataArray metadata read")
    except Exception as e:
        logging.warning(f"Failed to read metadata from xarray.DataArray: {e}")

    # geopandas
    if not payload:
        try:
            import geopandas as gpd  # type: ignore

            if isinstance(layer, gpd.GeoDataFrame):
                payload = dict(getattr(layer, "attrs", {}) or {})
        except ImportError:
            logging.debug(
                "geopandas not available; skipping GeoDataFrame metadata read"
            )
        except Exception as e:
            logging.warning(f"Failed to read metadata from GeoDataFrame: {e}")

    # networkx
    if not payload:
        try:
            import networkx as nx  # type: ignore

            if isinstance(layer, nx.Graph):
                payload = dict(layer.graph.get("metadata", {}) or {})
        except ImportError:
            logging.debug("networkx not available; skipping Graph metadata read")
        except Exception as e:
            logging.warning(f"Failed to read metadata from networkx.Graph: {e}")

    # pyarrow.Table / GeoArrow: read JSON from schema metadata key 'ghsci:metadata'
    if not payload:
        try:
            import json as _json

            import pyarrow as pa  # type: ignore

            if isinstance(layer, pa.Table) and layer.schema.metadata:
                blob = layer.schema.metadata.get(b"ghsci:metadata")
                if blob:
                    payload = dict(_json.loads(blob.decode("utf-8")))
        except ImportError:
            logging.debug("pyarrow not available; skipping Table metadata read")
        except Exception as e:
            logging.warning(f"Failed to read metadata from pyarrow.Table: {e}")

    # Filter to standard keys if any present
    if payload:
        return {k: v for k, v in payload.items() if k in STANDARD_KEYS}
    return {}
