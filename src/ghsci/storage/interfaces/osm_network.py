"""Typed port for reading a minimal routable network from an OSM PBF.

The port exposes scientific tables, not SQL or a database connection. Concrete
PBF decoding belongs to a storage adapter; topology processing belongs to the
backend-neutral spatial core.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class OsmTagExclusion:
    key: str
    pattern: str


@dataclass(frozen=True, slots=True)
class OsmNetworkReadSpec:
    required_tags: tuple[str, ...]
    exclusions: tuple[OsmTagExclusion, ...]
    bidirectional: bool


@dataclass(frozen=True, slots=True)
class OsmNetworkReadStats:
    source_objects: int
    selected_ways: int
    selected_nodes: int
    guarded_nodes: int
    forward_segments: int
    directed_segments: int
    spill_bytes: int = 0


@dataclass(slots=True)
class RawDirectedNetwork:
    """Minimal EPSG:4326 node/edge GeoDataFrames plus extraction evidence."""

    nodes: Any
    edges: Any
    stats: OsmNetworkReadStats


class OsmPbfNetworkReader(Protocol):
    def read(
        self,
        *,
        pbf_path: Path,
        guarded_polygon: Any,
        spec: OsmNetworkReadSpec,
    ) -> RawDirectedNetwork: ...


__all__ = [
    "OsmNetworkReadSpec",
    "OsmNetworkReadStats",
    "OsmPbfNetworkReader",
    "OsmTagExclusion",
    "RawDirectedNetwork",
]
