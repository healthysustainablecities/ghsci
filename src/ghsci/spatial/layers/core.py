from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Generic, Optional, TypeVar


T = TypeVar("T")


@dataclass
class Layer(Generic[T]):
    """Generic, first-class data layer wrapper.

    This wrapper is intentionally lightweight. It makes metadata a first-class
    concern while keeping the underlying payload in its native form.

    Fields
    - data: native payload (e.g., GeoDataFrame, xarray.DataArray, networkx.Graph, pyarrow.Table)
    - metadata: authoritative metadata dictionary for the layer
    - kind: coarse category string: "vector" | "raster" | "network" | "table" | "generic"
    - name: optional logical name for referencing this layer in higher-level workflows
    """

    data: T
    metadata: Dict[str, Any]
    kind: str
    name: Optional[str] = None


__all__ = ["Layer"]


