"""Codecs for unified caching.

A codec controls how values are stored in the disk cache.

- Small values: store directly (pickle via diskcache)
- Large values: store a small pointer dict in diskcache and write heavy bytes to an artifact file
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, TypeVar

from ghsci.cache.artifacts import (
    load_geodataframe_from_geoparquet,
    load_graph_from_geopackage,
    load_raster_from_cog,
    save_geodataframe_to_geoparquet,
    save_graph_to_geopackage,
    save_raster_to_cog,
)

T = TypeVar("T")


@dataclass(frozen=True)
class GraphGeoPackageCodec:
    filename: str = "graph.gpkg"

    def dump(self, value: Any, *, artifact_dir: Path) -> Dict[str, Any]:
        artifact_dir.mkdir(parents=True, exist_ok=True)
        return save_graph_to_geopackage(value, artifact_dir / self.filename)

    def load(self, stored: Any) -> Any:
        if not isinstance(stored, dict):
            raise TypeError("Expected pointer dict for graph")
        return load_graph_from_geopackage(stored)


@dataclass(frozen=True)
class RasterCogCodec:
    filename: str = "data.cog.tif"
    compression: str = "lzw"

    def dump(self, value: Any, *, artifact_dir: Path) -> Dict[str, Any]:
        artifact_dir.mkdir(parents=True, exist_ok=True)
        return save_raster_to_cog(
            value, artifact_dir / self.filename, compression=self.compression
        )

    def load(self, stored: Any) -> Any:
        if not isinstance(stored, dict):
            raise TypeError("Expected pointer dict for raster")
        return load_raster_from_cog(stored)


@dataclass(frozen=True)
class GeoParquetCodec:
    filename: str = "data.parquet"

    def dump(self, value: Any, *, artifact_dir: Path) -> Dict[str, Any]:
        artifact_dir.mkdir(parents=True, exist_ok=True)
        return save_geodataframe_to_geoparquet(value, artifact_dir / self.filename)

    def load(self, stored: Any) -> Any:
        if not isinstance(stored, dict):
            raise TypeError("Expected pointer dict for geodataframe")
        return load_geodataframe_from_geoparquet(stored)
