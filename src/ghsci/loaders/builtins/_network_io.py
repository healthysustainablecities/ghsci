"""Shared read/write path for the NetworkLoader artifact.

NetworkLoader persists the routable network as two GeoParquet files
(``nodes.parquet`` = osmid/x/y/Point, ``edges.parquet`` =
u/v/key/[length]/LineString[+]) referenced from the ``network`` sentinel
feature. Both SamplePointLoader and AccessibilityLoader rebuild the in-memory
osmnx graph from them, so the rebuild lives here once (DRY).

Encoding: **GeoArrow** when the geometry column is homogeneous (the common case —
nodes are always Point, edges usually all LineString), which gives zero-copy
reads + GPU/web viz (lonboard/deck.gl). Edges can become mixed (osmnx
``consolidate_intersections`` may emit MultiLineString), in which case we fall
back to standard **WKB** encoding for that file rather than crash — geopandas
reads both transparently.

Rebuilding the full osmnx graph (via ``graph_from_gdfs``) — rather than just a
rustworkx graph — is deliberate: SamplePointLoader interpolates along edge
geometry and the (legacy) intersection-density path calls
``consolidate_intersections``, both of which want the osmnx graph. The round
trip is lossless for the node coords + edge length/geometry the consumers use.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ghsci.loaders.runner import LoaderRunResult


def _write_geoparquet(gdf: Any, path: Path) -> None:
    """Write a GeoDataFrame to GeoParquet, preferring GeoArrow encoding but
    falling back to WKB when the geometry column isn't a single homogeneous
    type (GeoArrow requires homogeneity; mixed LineString/MultiLineString edges
    from ``consolidate_intersections`` would otherwise raise)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        gdf.to_parquet(path, geometry_encoding="geoarrow", index=False)
    except ValueError:
        # Mixed geometry types → GeoArrow rejects; WKB handles anything.
        gdf.to_parquet(path, index=False)


def write_network_parquet(graph: Any, nodes_path: Path, edges_path: Path) -> None:
    """Write ``graph`` as two GeoParquet files: ``nodes_path`` (osmid, x, y,
    [street_count], Point) and ``edges_path`` (u, v, key, [length], geometry).

    Trimmed to the columns the consumers need to rebuild the routing graph +
    interpolate sample points + run ``consolidate_intersections`` (other osmnx
    tag columns can be list/mixed-typed and are irrelevant — dropping them keeps
    the parquet clean). Rows are sorted so the bytes are deterministic for a
    fixed graph (stable content-address). The single writer shared by
    NetworkLoader and test fixtures.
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
    edges_flat = edges_gdf.reset_index()[edge_cols].sort_values(["u", "v", "key"])

    _write_geoparquet(nodes_flat, nodes_path)
    _write_geoparquet(edges_flat, edges_path)


def read_network_target_crs(network_result: LoaderRunResult) -> str:
    """Read the network's metric ``target_crs`` from the upstream ``network``
    sentinel's ``attributes_json`` — without deserialising the GeoParquet or
    rebuilding the graph. Use this when only the CRS is needed (e.g. the
    ``grid`` origin model reprojects grid-cell centroids into the network's
    metric space but never walks edges). Raises if the sentinel is missing."""
    feats = network_result.applied.get("features", [])
    sentinel = next((f for f in feats if f.type_slug == "network"), None)
    if sentinel is None:
        raise ValueError(
            "upstream 'network' loader produced no sentinel feature; "
            "cannot read the network CRS."
        )
    crs = sentinel.attributes_json.get("target_crs")
    return str(crs) if crs else "EPSG:3857"


def network_crs(graph: Any) -> str:
    """The CRS a rebuilt graph is stored in (``graph.graph["crs"]``, which
    ``load_network_graph`` stamps from the sentinel), defaulting to ``EPSG:3857``
    when absent. The single reader of the in-memory graph's CRS, shared by the
    sample-point and accessibility consumers."""
    crs = graph.graph.get("crs") if hasattr(graph, "graph") else None
    if crs is None:
        return "EPSG:3857"
    return crs if isinstance(crs, str) else str(crs)


def load_network_graph(network_result: LoaderRunResult) -> Any:
    """Rebuild the osmnx graph from the upstream ``network`` sentinel's
    GeoParquet nodes+edges. Raises if the sentinel or either file is missing."""
    feats = network_result.applied.get("features", [])
    sentinel = next((f for f in feats if f.type_slug == "network"), None)
    if sentinel is None:
        raise ValueError(
            "upstream 'network' loader produced no sentinel feature; "
            "cannot load the routing graph."
        )
    attrs = sentinel.attributes_json
    nodes_path = Path(attrs["nodes_path"])
    edges_path = Path(attrs["edges_path"])
    for part in (nodes_path, edges_path):
        if not part.is_file():
            raise FileNotFoundError(f"network artifact {part!s} missing on disk.")
    import geopandas as gpd
    import osmnx as ox

    # The sentinel's ``target_crs`` and the parquet's embedded CRS are co-written
    # in the same NetworkLoader run from the same graph, so they're always
    # consistent — use the clean ``target_crs`` string as the graph attr.
    target_crs = attrs.get("target_crs", "EPSG:3857")
    nodes_gdf = gpd.read_parquet(nodes_path).set_index("osmid")
    edges_gdf = gpd.read_parquet(edges_path).set_index(["u", "v", "key"])
    if nodes_gdf.crs is None:
        nodes_gdf = nodes_gdf.set_crs(target_crs)
    if edges_gdf.crs is None:
        edges_gdf = edges_gdf.set_crs(target_crs)
    return ox.graph_from_gdfs(nodes_gdf, edges_gdf, graph_attrs={"crs": target_crs})
