"""The pure pieces of legacy GHSCI's street-network build.

Legacy (``_03_create_network_resources``) reads the network as a directed OSMnx
graph, folds it into an undirected one with networkx's ``to_undirected``, drops
short dead ends, and projects it. The fold is networkx's own, so it is called, not
copied; what is here is the one step legacy wrote itself, the dead-end prune, the
rule for when legacy could have fetched the data in one request, and the identity
hash of the result.
"""

from __future__ import annotations

import hashlib
from typing import Any

import networkx as nx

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


def prune_short_dangles(graph: Any, threshold_m: float) -> tuple[int, int]:
    """Remove short dead-end edges and the nodes they leave alone, in one pass.

    A transcription of legacy's ``prune_short_dangles`` (``_03:231-256``), which
    legacy runs on the folded graph with half the sample-point interval: an edge
    shorter than ``threshold_m`` with an end of degree 1 goes, judged on the degrees
    before any removal, so a chain of short stubs is not eaten from its leaf inward.
    An edge with no ``length`` is never short. Returns ``(edges_removed,
    nodes_removed)``; ``graph`` is changed in place.
    """
    to_remove = [
        (u, v, k)
        for u, v, k, data in graph.edges(keys=True, data=True)
        if float(data.get("length", float("inf"))) < threshold_m
        and (graph.degree(u) == 1 or graph.degree(v) == 1)
    ]
    graph.remove_edges_from(to_remove)
    orphans = list(nx.isolates(graph))
    graph.remove_nodes_from(orphans)
    return len(to_remove), len(orphans)


def merged_distinct_ways(graph: Any) -> int:
    """How many pairs of opposite arcs carry the same key but come from different OSM
    ways. ``to_undirected`` merges such a pair onto one edge whose attributes are the
    last-visited arc's where both have one and the first's where only it does, so a
    street is lost and the survivor is of mixed origin; a two-way street, whose two
    arcs come from one way, is not counted."""

    def ways(data: dict[str, Any]) -> frozenset[Any]:
        osmid = data.get("osmid")
        return frozenset(osmid if isinstance(osmid, list) else [osmid])

    merged = 0
    for u, v, key, data in graph.edges(keys=True, data=True):
        if u < v and graph.has_edge(v, u, key) and ways(graph[v][u][key]) != ways(data):
            merged += 1
    return merged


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
