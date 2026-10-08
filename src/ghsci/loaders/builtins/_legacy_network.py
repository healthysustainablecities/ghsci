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
import struct
from typing import Any

import networkx as nx

#: Selected nodes above which the fold is refused. The fold copies every edge's
#: attributes and geometry (``to_undirected`` deep-copies them) on top of OSMnx's own
#: graph, and a columnar port certified against it does not exist yet. The process grew
#: by 6.0 KB per selected node on Las Palmas 2025 (67,866 nodes) and on a Turin region
#: (134,183), so this limit is about 9 GB, well inside a 24 GiB worker.
LEGACY_FOLD_MAX_SELECTED_NODES = 1_500_000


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
    (so the direction it is stored in) and its way kind."""
    digest = hashlib.sha256()
    digest.update(b"legacy-fold-network-v1\0nodes\0")
    for node in nodes.sort_values("osmid").itertuples(index=False):
        digest.update(str(node.osmid).encode())
        digest.update(b"\0")
        digest.update(
            struct.pack("!ddq", float(node.x), float(node.y), node.street_count)
        )
        digest.update(node.geometry.wkb)
    digest.update(b"\0edges\0")
    for edge in edges.sort_values(["u", "v", "key"]).itertuples(index=False):
        digest.update(f"{edge.u}\0{edge.v}\0{edge.key}\0".encode())
        digest.update(struct.pack("!d", float(edge.length)))
        geometry = edge.geometry.wkb
        digest.update(struct.pack("!Q", len(geometry)))
        digest.update(geometry)
        digest.update(str(edge.highway).encode())
        digest.update(b"\0")
    return digest.hexdigest()
