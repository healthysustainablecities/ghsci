"""What the legacy street-network fold needs beside its builder
(``spatial/columnar_fold_build.py``): the rule for when legacy could have fetched the
data in one request, and the identity hash of the folded network.
"""

from __future__ import annotations

import hashlib
from typing import Any

from ghsci.spatial.table_digest import (
    Field,
    byte_lengths,
    packed_bytes,
    real_numbers,
    text_bytes,
    update_rows,
    whole_numbers,
    wkb_bytes,
)


def legacy_single_overpass_request(guarded_polygon: Any) -> bool:
    """Whether OSMnx would have fetched ``guarded_polygon`` from Overpass in one
    request, as legacy did for a study region of ordinary size.

    OSMnx takes the convex hull of a multi-part or oversized polygon and cuts it into
    quadrats when its projected area exceeds ``settings.max_query_area_size``; the
    responses are then merged in request order, which is not type-then-id order, and
    the fold's directions and keys follow that order. A PBF read in id order cannot
    reproduce a legacy run made in several requests."""
    import osmnx as ox
    from shapely.geometry import MultiPolygon

    projected: Any
    projected, _ = ox.projection.project_geometry(guarded_polygon)
    area = (
        projected.convex_hull.area
        if isinstance(projected, MultiPolygon)
        else projected.area
    )
    return bool(area <= ox.settings.max_query_area_size)


def legacy_network_sha256(nodes: Any, edges: Any) -> str:
    """Hash of the folded network's scientific content: every node and its street
    count, every edge with its key, the order of its ends, its length, its geometry
    (so the direction it is stored in) and its way kind.

    Per node in id order: ``str(osmid)``, NUL, ``struct.pack("!ddq", x, y,
    street_count)`` and the WKB; per edge in ``(u, v, key)`` order: ``u``, ``v`` and
    ``key`` each followed by NUL, ``"!d"`` length, the WKB's length (``"!Q"``), the
    WKB, the way kind and NUL. Built a column at a time (``table_digest``): the
    bytes the row loop fed ``hashlib``, so the same hex."""

    def node_fields(rows: Any) -> list[Field]:
        return [
            text_bytes(rows["osmid"]),
            b"\0",
            packed_bytes(
                len(rows),
                (">f8", real_numbers(rows["x"])),
                (">f8", real_numbers(rows["y"])),
                (">i8", whole_numbers(rows["street_count"])),
            ),
            wkb_bytes(rows["geometry"]),
        ]

    def edge_fields(rows: Any) -> list[Field]:
        geometry = wkb_bytes(rows["geometry"])
        return [
            text_bytes(rows["u"]),
            b"\0",
            text_bytes(rows["v"]),
            b"\0",
            text_bytes(rows["key"]),
            b"\0",
            packed_bytes(
                len(rows),
                (">f8", real_numbers(rows["length"])),
                (">u8", byte_lengths(geometry)),
            ),
            geometry,
            text_bytes(rows["highway"]),
            b"\0",
        ]

    digest = hashlib.sha256()
    digest.update(b"legacy-fold-network-v1\0nodes\0")
    update_rows(digest, nodes.sort_values("osmid"), node_fields)
    digest.update(b"\0edges\0")
    update_rows(digest, edges.sort_values(["u", "v", "key"]), edge_fields)
    return digest.hexdigest()
