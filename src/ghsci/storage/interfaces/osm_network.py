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


@dataclass(slots=True)
class RawWayTables:
    """The ways a profile selects, and the nodes they reference, as flat arrays.

    What the legacy fold's columnar engine starts from. Everything is in OSM id
    order, which is the order of an Overpass response (the order legacy GHSCI built
    its graph in), whatever order the file holds its elements in. No geometry
    object and no string column is built: ``way_highway`` is a code into
    ``highway_values``, and the two direction facts are booleans.

    ``node_id`` (ascending, unique), ``lon`` and ``lat`` (rounded to the seven
    decimals of OSM's precision, as the XML an OSMnx read starts from has them)
    describe every node a selected way references, wherever it lies: the area is
    cut later, by the engine. ``ref_way`` and ``ref_node`` list each way's node
    references in the way's own order (``ref_way`` indexes the ``way_*`` arrays).
    """

    node_id: Any
    lon: Any
    lat: Any
    way_id: Any
    way_oneway: Any
    way_reversed: Any
    way_highway: Any
    highway_values: tuple[str, ...]
    ref_way: Any
    ref_node: Any
    stats: OsmNetworkReadStats


class OsmPbfNetworkReader(Protocol):
    def read(
        self,
        *,
        pbf_path: Path,
        guarded_polygon: Any,
        spec: OsmNetworkReadSpec,
    ) -> RawDirectedNetwork: ...


class OsmPbfWayReader(Protocol):
    def read_ways(
        self,
        *,
        pbf_path: Path,
        bounds: tuple[float, float, float, float],
        spec: OsmNetworkReadSpec,
    ) -> RawWayTables: ...


__all__ = [
    "OsmNetworkReadSpec",
    "OsmNetworkReadStats",
    "OsmPbfNetworkReader",
    "OsmPbfWayReader",
    "OsmTagExclusion",
    "RawDirectedNetwork",
    "RawWayTables",
]
