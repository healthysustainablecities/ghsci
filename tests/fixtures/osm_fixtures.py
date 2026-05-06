"""Shared OSM PBF fixtures for M8 test files.

Centralizes the synthetic-PBF builder so unit + contract +
integration tests don't drift. Single edit point when fixture
shape changes (e.g. slice 3 adds relations for the POI loader,
slice 4 changes node tag mix for the network loader).
"""

from __future__ import annotations

from pathlib import Path

from osmium import SimpleWriter
from osmium.osm.mutable import Node, Way


def write_tiny_pbf(path: Path) -> None:
    """Synthesize a small valid OSM PBF: 4 nodes (2 amenity-tagged),
    1 way (footway). Total ~280 bytes; enough for QuackOSM to
    land valid GeoParquet records around the Monaco coordinates
    ``(7.42, 43.73)``."""
    with SimpleWriter(str(path)) as w:
        w.add_node(
            Node(
                id=1,
                location=(7.4200, 43.7300),
                tags={"amenity": "cafe", "name": "TestCafe"},
            )
        )
        w.add_node(
            Node(
                id=2,
                location=(7.4210, 43.7310),
                tags={"amenity": "school"},
            )
        )
        w.add_node(Node(id=3, location=(7.4205, 43.7305)))
        w.add_node(Node(id=4, location=(7.4215, 43.7315)))
        w.add_way(Way(id=10, nodes=[3, 4], tags={"highway": "footway"}))


__all__ = ["write_tiny_pbf"]
