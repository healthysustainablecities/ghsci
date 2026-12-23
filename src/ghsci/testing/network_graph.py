"""Write an OSMnx graph as the network artifact, for tests and synthetic projects.

The application builds its networks as tables and never holds a graph; fixtures are
easier to write as one, and the tests' OSMnx reference gives one.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from ghsci.spatial.network_io import _assert_finite_geometry, _write_geoparquet


def highway_text(value: Any) -> str | None:
    """A way's ``highway`` as one string: the value itself, or, where OSMnx
    simplification merged ways of different kinds, the sorted distinct values joined
    by ``|``. OSMnx lists them in set order, which follows the hash seed, so the
    stored text is the only form that is the same on every run. OSM values never
    contain ``|``, so a single kind is the text without one."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, list | tuple | set | frozenset):
        return "|".join(sorted({str(item) for item in value}))
    return str(value)


def write_network_parquet(
    graph: Any, nodes_path: Path, edges_path: Path, *, highway: bool = False
) -> tuple[Any, Any]:
    """Write ``graph`` as two GeoParquet files: ``nodes_path`` (osmid, x, y,
    [street_count], Point) and ``edges_path`` (u, v, key, [length], geometry,
    [highway]). Returns the two frames as written.

    Trimmed to the columns the consumers need to rebuild the routing graph +
    interpolate sample points + run ``consolidate_intersections`` (other osmnx
    tag columns can be list/mixed-typed and are irrelevant — dropping them keeps
    the parquet clean). Rows are sorted so the bytes are deterministic for a
    fixed graph.

    ``highway`` adds the way kind as a column (:func:`highway_text`): legacy GHSCI
    keeps trunk roads out of the origins by it, and only the legacy fold artifact
    carries it, so every other artifact keeps its bytes.
    """
    import osmnx as ox

    nodes_gdf, edges_gdf = ox.graph_to_gdfs(graph)

    node_cols = ["osmid", "x", "y", "geometry"]
    # ``street_count`` (osmnx node degree marker) lets the intersection-density
    # path reconstruct intersections faithfully when present; harmless otherwise.
    if "street_count" in nodes_gdf.columns:
        node_cols.insert(3, "street_count")
    nodes_flat = nodes_gdf.reset_index()[node_cols].sort_values("osmid")

    edge_cols = ["u", "v", "key", "geometry"]
    if "length" in edges_gdf.columns:
        edge_cols.insert(3, "length")
    edges_all = edges_gdf.reset_index()
    if highway:
        edges_all["highway"] = (
            edges_all["highway"].map(highway_text)
            if "highway" in edges_all.columns
            else None
        )
        edge_cols.append("highway")
    edges_flat = edges_all[edge_cols].sort_values(["u", "v", "key"])
    # The writes below copy again, and these still hold every way tag.
    del nodes_gdf, edges_gdf, edges_all

    # Validate the exact geometry about to be persisted — catches a wrong metric_crs
    # AND the edge-reprojection heuristic's metres-as-degrees overflow (which corrupts
    # edges independently of nodes). Refuse rather than write a disconnected network.
    _assert_finite_geometry(nodes_flat, "nodes")
    _assert_finite_geometry(edges_flat, "edges")

    _write_geoparquet(nodes_flat, nodes_path)
    _write_geoparquet(edges_flat, edges_path)
    return nodes_flat, edges_flat
