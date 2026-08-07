"""Shared OSM PBF fixtures for M8 test files.

Centralizes the synthetic-PBF builder so unit + contract +
integration tests don't drift. Single edit point when fixture
shape changes (e.g. slice 3 adds relations for the POI loader,
slice 4 changes node tag mix for the network loader).
"""

from __future__ import annotations

from pathlib import Path

from osmium import SimpleWriter
from osmium.osm.mutable import Node, Relation, Way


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


#: The bbox `write_relation_hazard_pbf` is built around. Only node 101 and the
#: west end of the straddling way fall inside it.
HAZARD_BBOX = (7.4200, 43.7300, 7.4220, 43.7320)


def write_relation_hazard_pbf(path: Path) -> None:
    """A PBF shaped to break a naive AOI clip.

    ``write_tiny_pbf`` cannot express the hazard the pre-clip has to survive: it
    has four nodes, one way and no relations, so every clipping rule produces the
    same answer on it and every assertion is vacuous.

    This one contains the two shapes that actually bite:

    * **A multipolygon whose ring leaves the bbox.** Three ways form the outer
      ring; only the first has a node inside ``HAZARD_BBOX``. A clip that keeps
      just the intersecting way leaves the relation referencing two ways it did
      not keep — and QuackOSM ANTI-JOINs away any element with an unresolvable
      ref, so the whole park silently vanishes. That is the failure mode
      ``OpenSpaceLoader``'s area gates would then compute against.
    * **A way straddling the boundary.** Node 301 is inside, 302 is outside. A
      clip that keeps the way but not node 302 deletes the way entirely; one that
      truncates the geometry shrinks it. Both are wrong — the whole way must
      survive, because area and diameter are measured on the whole polygon.
    """
    with SimpleWriter(str(path)) as w:
        # Ring corner inside the bbox; the rest of the ring outside it.
        w.add_node(Node(id=101, location=(7.4210, 43.7310)))
        w.add_node(Node(id=102, location=(7.4310, 43.7310)))
        w.add_node(Node(id=103, location=(7.4310, 43.7410)))
        w.add_node(Node(id=104, location=(7.4210, 43.7410)))
        w.add_way(Way(id=201, nodes=[101, 102]))
        w.add_way(Way(id=202, nodes=[102, 103]))
        w.add_way(Way(id=203, nodes=[103, 104, 101]))
        w.add_relation(
            Relation(
                id=301,
                members=[("w", 201, "outer"), ("w", 202, "outer"), ("w", 203, "outer")],
                tags={"type": "multipolygon", "leisure": "park", "name": "EdgePark"},
            )
        )
        # Straddling way: one node in, one out.
        w.add_node(Node(id=401, location=(7.4215, 43.7315)))
        w.add_node(Node(id=402, location=(7.4400, 43.7315)))
        w.add_way(Way(id=501, nodes=[401, 402], tags={"highway": "residential"}))


def write_consumer_scope_pbf(path: Path) -> None:
    """Geometry relations plus an irrelevant long-distance route dependency.

    The local multipolygon and boundary must be complete in an AOI extract.
    The route relation itself may be retained, but its remote member way must
    not pull unrelated nodes into the consumer-scoped PBF: QuackOSM only
    materializes ``boundary`` and ``multipolygon`` relation geometries.
    """
    with SimpleWriter(str(path)) as writer:
        writer.add_node(Node(id=1, location=(7.4210, 43.7310)))
        writer.add_node(Node(id=2, location=(7.4310, 43.7310)))
        writer.add_node(Node(id=3, location=(7.4310, 43.7410)))
        writer.add_node(Node(id=4, location=(7.4210, 43.7410)))
        writer.add_node(Node(id=30, location=(7.4215, 43.7315)))
        writer.add_node(Node(id=31, location=(7.4400, 43.7315)))
        writer.add_node(Node(id=40, location=(8.0, 45.0)))
        writer.add_node(Node(id=41, location=(8.1, 45.1)))

        writer.add_way(Way(id=10, nodes=[1, 2]))
        writer.add_way(Way(id=11, nodes=[2, 3]))
        writer.add_way(Way(id=12, nodes=[3, 4, 1]))
        writer.add_way(Way(id=32, nodes=[30, 31], tags={"highway": "residential"}))
        writer.add_way(Way(id=42, nodes=[40, 41], tags={"highway": "residential"}))

        writer.add_relation(
            Relation(
                id=20,
                members=[("w", 10, "outer"), ("w", 11, "outer"), ("w", 12, "outer")],
                tags={"type": "multipolygon", "leisure": "park"},
            )
        )
        writer.add_relation(
            Relation(
                id=21,
                members=[("w", 10, "outer"), ("w", 11, "outer"), ("w", 12, "outer")],
                tags={"type": "boundary", "boundary": "national_park"},
            )
        )

        # Local route member touches the AOI; the second member is remote.
        writer.add_relation(
            Relation(
                id=50,
                members=[("w", 32, ""), ("w", 42, "")],
                tags={"type": "route", "route": "road"},
            )
        )


__all__ = [
    "HAZARD_BBOX",
    "write_consumer_scope_pbf",
    "write_relation_hazard_pbf",
    "write_tiny_pbf",
]
