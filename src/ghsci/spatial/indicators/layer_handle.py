from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import geopandas as gpd

from ghsci.api.models import LayerSource, LayerSourceType, LayerSpec

from .fingerprints import (
    LayerFingerprint,
    fingerprint_database,
    fingerprint_file,
    fingerprint_service,
)


@dataclass
class LayerHandle:
    """Lazy handle for an input layer.

    This object represents a declared input layer. It defers loading/decoding until the
    indicator explicitly requests a concrete representation (GeoPandas/Arrow/DuckDB relation).

    The request/spec remains declarative; execution decisions happen at runtime.
    """

    name: str
    spec: LayerSpec
    source: LayerSource
    _loader: Callable[[], Any]
    _cached_obj: Any = None

    def fingerprint(self) -> LayerFingerprint:
        st = self.source.source_type
        if st == LayerSourceType.FILE:
            if not self.source.path:
                return LayerFingerprint(json.dumps({"type": "file", "path": None}))
            return fingerprint_file(self.source.path)
        if st == LayerSourceType.SERVICE:
            return fingerprint_service(
                service_url=str(self.source.service_url or ""), query=self.source.query
            )
        if st == LayerSourceType.DATABASE:
            return fingerprint_database(
                connection=str(self.source.connection or ""), query=self.source.query
            )
        return LayerFingerprint(json.dumps({"type": "unknown", "source_type": str(st)}))

    def _load_once(self) -> Any:
        if self._cached_obj is None:
            self._cached_obj = self._loader()
        return self._cached_obj

    def as_object(self) -> Any:
        return self._load_once()

    def as_geodataframe(self) -> gpd.GeoDataFrame:
        obj = self._load_once()
        if isinstance(obj, gpd.GeoDataFrame):
            return obj
        # Best-effort conversion for common cases
        if hasattr(obj, "to_frame") and hasattr(obj, "rio"):
            raise TypeError(
                f"Layer '{self.name}' is a raster-like object; cannot convert to GeoDataFrame"
            )
        if hasattr(obj, "geometry"):
            try:
                return gpd.GeoDataFrame(obj, geometry="geometry")
            except Exception as e:
                # Preserve exception details for better debugging
                raise TypeError(
                    f"Layer '{self.name}' cannot be represented as a GeoDataFrame "
                    f"(type={type(obj).__name__}): {type(e).__name__}: {e}"
                ) from e
        raise TypeError(
            f"Layer '{self.name}' cannot be represented as a GeoDataFrame (type={type(obj).__name__})"
        )

    def as_duckdb_relation(self, duckdb_session: Any) -> str:
        """Return an idempotent DuckDB relation name within the provided session.

        The provided object is expected to be a ctx-scoped DuckDBSession wrapper
        (not a raw connection). This keeps registration state inside the IndicatorContext.
        """

        return duckdb_session.ensure_layer_relation(self)
