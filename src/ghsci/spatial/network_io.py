"""Network-artifact read/write (spatial core).

NetworkLoader persists the routable network as two GeoParquet files
(``nodes.parquet`` = osmid/x/y/Point, ``edges.parquet`` =
u/v/key/[length]/LineString[+]) referenced from the ``network`` sentinel
feature. SamplePointLoader (via ``loaders/builtins/_network_result.py``) and
the accessibility indicators (``load_network_graph_from_feature``) rebuild the
in-memory osmnx graph from them, so the rebuild lives here once (DRY) — in the
neutral spatial core, because both the ingest and compute sides consume it and
the indicator code-identity hash must cover it (see ``ghsci.spatial``).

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

import math
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

# Serializes cold graph builds. ``lru_cache`` alone is thread-safe for the
# cache dict but does NOT prevent concurrent callers from BOTH running the
# body on a cold key — with the parallel indicator dispatcher that would mean
# N simultaneous parquet reads + ``graph_from_gdfs`` builds of the same
# city-sized graph (minutes of duplicate work and N× peak memory). The lock
# makes the first caller build while the rest wait and then hit the cache.
_GRAPH_BUILD_LOCK = threading.Lock()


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


def _assert_finite_geometry(gdf: Any, label: str) -> None:
    """Refuse to persist a GeoDataFrame whose geometry has non-finite coordinates.

    The network is projected into a metric CRS; if that projection overflows — a
    ``metric_crs`` that doesn't cover the region, OR the edge-reprojection heuristic
    in ``NetworkLoader._reproject_edge_geoms`` misjudging already-projected edges
    (metres treated as degrees → coordinates outside the CRS's finite bounds) — the
    coordinates become ``inf``/``NaN`` and the network renders as disconnected
    fragments. ``total_bounds`` is a cheap, vectorised proxy: a single non-finite
    coordinate anywhere makes one of its four values non-finite. Guards the actual
    bytes about to be written, covering both nodes and edges. ``len`` guard: an
    empty frame's bounds are ``NaN`` but emptiness is a separate (upstream) concern.
    """
    if len(gdf) and not all(math.isfinite(v) for v in gdf.total_bounds):
        raise ValueError(
            f"NetworkLoader: {label} geometry has non-finite coordinates — the "
            f"network would render as disconnected fragments, so it is refused. The "
            f"projection overflowed: a metric_crs that does not cover the region, or "
            f"an edge-reprojection mismatch."
        )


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

    # Validate the exact geometry about to be persisted — catches a wrong metric_crs
    # AND the edge-reprojection heuristic's metres-as-degrees overflow (which corrupts
    # edges independently of nodes). Refuse rather than write a disconnected network.
    _assert_finite_geometry(nodes_flat, "nodes")
    _assert_finite_geometry(edges_flat, "edges")

    _write_geoparquet(nodes_flat, nodes_path)
    _write_geoparquet(edges_flat, edges_path)


def write_network_tables_parquet(
    nodes: Any, edges: Any, nodes_path: Path, edges_path: Path
) -> None:
    """Persist already-canonical network tables without constructing NetworkX.

    This is the columnar counterpart to :func:`write_network_parquet`. It
    accepts only the stable ``network_v1`` artifact columns and applies the same
    finite-geometry and GeoArrow/WKB safeguards.
    """

    required_nodes = ["osmid", "x", "y", "street_count", "geometry"]
    required_edges = ["u", "v", "key", "length", "geometry"]
    missing_nodes = sorted(set(required_nodes) - set(nodes.columns))
    missing_edges = sorted(set(required_edges) - set(edges.columns))
    if missing_nodes or missing_edges:
        raise ValueError(
            "Network tables do not satisfy network_v1: "
            f"missing node columns={missing_nodes}, edge columns={missing_edges}."
        )
    nodes_flat = nodes[required_nodes].sort_values("osmid").reset_index(drop=True)
    edges_flat = (
        edges[required_edges].sort_values(["u", "v", "key"]).reset_index(drop=True)
    )
    _assert_finite_geometry(nodes_flat, "nodes")
    _assert_finite_geometry(edges_flat, "edges")
    _write_geoparquet(nodes_flat, nodes_path)
    _write_geoparquet(edges_flat, edges_path)


def require_target_crs(attributes_json: dict[str, Any]) -> str:
    """The sentinel's ``target_crs``, or raise. The network is stored in its
    metric ``target_crs`` (NOT EPSG:4326 — see the sample_point CRS gotcha in
    CLAUDE.md): silently assuming a default CRS here would make every spatial
    intersect downstream match nothing (zero containment relationships, tiles
    that 204), so a missing value must fail loud, not fall back."""
    crs = attributes_json.get("target_crs")
    if not crs:
        raise ValueError(
            "network sentinel feature carries no 'target_crs' attribute — the "
            "artifact was likely written by an older NetworkLoader. Re-apply "
            "the project to regenerate the network artifact; guessing a CRS "
            "would silently produce zero spatial matches downstream."
        )
    return str(crs)


def network_crs(graph: Any) -> str:
    """The CRS a rebuilt graph is stored in (``graph.graph["crs"]``, which
    the sentinel build path stamps from ``target_crs``). The single reader of
    the in-memory graph's CRS, shared by the sample-point and accessibility
    consumers. Raises when the attribute is absent — the graph is in its metric
    ``target_crs``, and assuming a default would silently break every spatial
    match downstream (see the sample_point CRS gotcha in CLAUDE.md)."""
    crs = graph.graph.get("crs") if hasattr(graph, "graph") else None
    if crs is None:
        raise ValueError(
            "network graph carries no 'crs' attribute — the artifact was "
            "likely written by an older NetworkLoader (its sentinel lacked "
            "target_crs). Re-apply the project to regenerate the network "
            "artifact; guessing a CRS would silently produce zero spatial "
            "matches downstream."
        )
    return crs if isinstance(crs, str) else str(crs)


@lru_cache(maxsize=16)
def _build_graph_cached(
    nodes_path: str, edges_path: str, target_crs: str, artifact_sha256: str
) -> Any:
    """Build (and cache) the osmnx graph from content-addressed GeoParquet.

    Bounded LRU keyed by the artifact identity (paths are content/input-addressed
    under ``artifact_dir`` and ``artifact_sha256`` pins the bytes), so the N
    accessibility producer indicators that run in one worker process build the
    graph **once** and reuse it — a transparent pure-function cache (same
    content-addressed principle as the Tier-2 artifact cache), not shared mutable
    state. The bound prevents unbounded growth in the long-lived API process.

    Consumers treat the returned graph as **read-only** (the rustworkx/KDTree
    build and edge walks never mutate it — the edge-index memo stamped onto the
    graph is an idempotent, GIL-atomic dict write), so sharing one instance is
    safe across the parallel indicator dispatcher's worker threads. Cold builds
    are serialized by ``_GRAPH_BUILD_LOCK`` (see its comment).
    """
    import geopandas as gpd
    import osmnx as ox

    nodes_gdf = gpd.read_parquet(nodes_path).set_index("osmid")
    edges_gdf = gpd.read_parquet(edges_path).set_index(["u", "v", "key"])
    if nodes_gdf.crs is None:
        nodes_gdf = nodes_gdf.set_crs(target_crs)
    if edges_gdf.crs is None:
        edges_gdf = edges_gdf.set_crs(target_crs)
    return ox.graph_from_gdfs(nodes_gdf, edges_gdf, graph_attrs={"crs": target_crs})


def graph_from_sentinel_attrs(attrs: dict[str, Any]) -> Any:
    """Load the routing graph from a network sentinel's ``attributes_json``
    (``nodes_path``/``edges_path``/``target_crs``/``artifact_sha256``). The
    single build path shared by the loader-result and feature-row entry points.
    The ``target_crs`` and the parquet's embedded CRS are co-written from the
    same graph, so the clean ``target_crs`` string is authoritative."""
    nodes_path = Path(attrs["nodes_path"])
    edges_path = Path(attrs["edges_path"])
    for part in (nodes_path, edges_path):
        if not part.is_file():
            raise FileNotFoundError(f"network artifact {part!s} missing on disk.")
    target_crs = require_target_crs(attrs)
    with _GRAPH_BUILD_LOCK:
        return _build_graph_cached(
            str(nodes_path),
            str(edges_path),
            target_crs,
            str(attrs.get("artifact_sha256", "")),
        )


def load_network_graph_from_feature(sentinel_feature: Any) -> Any:
    """Rebuild the osmnx graph from a ``network`` sentinel **feature row** (the
    indicator entry point — the accessibility producers read the sentinel via
    ``FeatureInput("network")``). ``sentinel_feature`` is a ``FeatureRow`` whose
    ``attributes_json`` carries the artifact paths + ``target_crs``."""
    if getattr(sentinel_feature, "type_slug", None) != "network":
        raise ValueError(
            "expected a 'network' sentinel feature to load the routing graph; "
            f"got type_slug={getattr(sentinel_feature, 'type_slug', None)!r}."
        )
    return graph_from_sentinel_attrs(sentinel_feature.attributes_json)
