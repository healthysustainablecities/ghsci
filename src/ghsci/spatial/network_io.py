"""Network-artifact read/write (spatial core).

NetworkLoader persists the routable network as two GeoParquet files
(``nodes.parquet`` = osmid/x/y/Point, ``edges.parquet`` =
u/v/key/[length]/LineString[+]) referenced from the ``network`` sentinel
feature. Sampling and accessibility consume these canonical tables directly;
the OSMnx graph adapter remains only for legacy/rollback compatibility. Both
adapters live in this neutral spatial core because ingest and compute consume
the artifact and the indicator code-identity hash must cover it.

Encoding: **GeoArrow** when the geometry column is homogeneous (the common case —
nodes are always Point, edges usually all LineString), which gives zero-copy
reads + GPU/web viz (lonboard/deck.gl). Edges can become mixed (osmnx
``consolidate_intersections`` may emit MultiLineString), in which case we fall
back to standard **WKB** encoding for that file rather than crash — geopandas
reads both transparently.

The table-native path reads node coordinates without redundant Point objects,
walks edge geometry directly, builds rustworkx/KDTree/STRtree routing
structures without NetworkX, and reproduces geometric intersection
consolidation from stored ``street_count`` and node coordinates.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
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
_TABLE_READ_LOCK = threading.Lock()


@dataclass(frozen=True)
class NetworkTables:
    """Canonical ``network_v1`` tables consumed without a NetworkX copy.

    ``nodes`` intentionally excludes its redundant Point geometry: ``x``/``y``
    are sufficient for routing and sampling and avoid materialising 176k
    shapely objects on a Rome-scale network. ``edges`` retains geometry because
    edge walking and destination snapping require the true polylines.

    The frames are shared through a bounded content-addressed cache and must be
    treated as read-only by consumers.
    """

    nodes: Any
    edges: Any
    target_crs: str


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
def _read_network_tables_cached(
    nodes_path: str, edges_path: str, target_crs: str, artifact_sha256: str
) -> NetworkTables:
    """Read only the canonical columns table-native consumers require."""
    import geopandas as gpd
    import pandas as pd
    import pyarrow.parquet as pq
    from pyproj import CRS

    del artifact_sha256  # cache-key identity; paths alone are not immutable contracts
    node_columns = set(pq.read_schema(nodes_path).names)
    selected_node_columns = ["osmid", "x", "y"]
    if "street_count" in node_columns:
        selected_node_columns.append("street_count")
    nodes = pd.read_parquet(
        nodes_path,
        columns=selected_node_columns,
    )
    if "street_count" not in nodes.columns:
        # Pre-network_v1 test/compatibility artifacts omitted the attribute.
        # OSMnx's old consolidate path retained such nodes because its
        # streets_per_node mapping was empty, so a non-dead-end default keeps
        # identical behavior. Production network_v1 always stores the column.
        nodes["street_count"] = 2
    edge_columns = set(pq.read_schema(edges_path).names)
    selected_edge_columns = ["u", "v", "key"]
    if "length" in edge_columns:
        selected_edge_columns.append("length")
    selected_edge_columns.append("geometry")
    edges = gpd.read_parquet(
        edges_path,
        columns=selected_edge_columns,
    )
    if "length" not in edges.columns:
        # Same pre-network_v1 compatibility contract as the graph adapter:
        # routing falls back to straight-line endpoint distance, while the
        # spatial index continues to use the stored true geometry.
        edges["length"] = 0.0
        edges = edges[["u", "v", "key", "length", "geometry"]]
    if edges.crs is None:
        edges = edges.set_crs(target_crs)
    elif CRS.from_user_input(edges.crs) != CRS.from_user_input(target_crs):
        raise ValueError(
            "network edge-table CRS does not match sentinel target_crs: "
            f"{edges.crs!s} != {target_crs}"
        )
    return NetworkTables(nodes=nodes, edges=edges, target_crs=target_crs)


def network_tables_from_sentinel_attrs(attrs: dict[str, Any]) -> NetworkTables:
    """Load canonical tables from network sentinel attributes.

    Unlike :func:`graph_from_sentinel_attrs`, this path never imports OSMnx or
    allocates NetworkX node/edge dictionaries. The cold read is serialized so
    concurrent indicator producers share one materialization.
    """
    with _TABLE_READ_LOCK:
        return _read_network_tables_cached(*_artifact_cache_key(attrs))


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


def _artifact_cache_key(attrs: dict[str, Any]) -> tuple[str, str, str, str]:
    """Validated ``(nodes, edges, target_crs, sha)`` — the key BOTH readers use.

    Extracted because the graph reader and the table reader had this prelude
    twice, verbatim. The duplication mattered beyond tidiness: the tuple is an
    ``lru_cache`` key, so the two copies drifting by one element would quietly
    split the cache instead of failing, and the "missing on disk" message is
    asserted by tests against both paths.
    """

    nodes_path = Path(attrs["nodes_path"])
    edges_path = Path(attrs["edges_path"])
    for part in (nodes_path, edges_path):
        if not part.is_file():
            raise FileNotFoundError(f"network artifact {part!s} missing on disk.")
    return (
        str(nodes_path),
        str(edges_path),
        require_target_crs(attrs),
        str(attrs.get("artifact_sha256", "")),
    )


def _network_sentinel_attrs(sentinel_feature: Any, *, purpose: str) -> dict[str, Any]:
    """``attributes_json`` off a ``network`` sentinel feature row, guarded."""

    if getattr(sentinel_feature, "type_slug", None) != "network":
        raise ValueError(
            f"expected a 'network' sentinel feature to {purpose}; "
            f"got type_slug={getattr(sentinel_feature, 'type_slug', None)!r}."
        )
    attrs: dict[str, Any] = sentinel_feature.attributes_json
    return attrs


def graph_from_sentinel_attrs(attrs: dict[str, Any]) -> Any:
    """Load the routing graph from a network sentinel's ``attributes_json``
    (``nodes_path``/``edges_path``/``target_crs``/``artifact_sha256``). The
    single build path shared by the loader-result and feature-row entry points.
    The ``target_crs`` and the parquet's embedded CRS are co-written from the
    same graph, so the clean ``target_crs`` string is authoritative."""
    with _GRAPH_BUILD_LOCK:
        return _build_graph_cached(*_artifact_cache_key(attrs))


def load_network_graph_from_feature(sentinel_feature: Any) -> Any:
    """Rebuild the osmnx graph from a ``network`` sentinel **feature row** (the
    indicator entry point — the accessibility producers read the sentinel via
    ``FeatureInput("network")``). ``sentinel_feature`` is a ``FeatureRow`` whose
    ``attributes_json`` carries the artifact paths + ``target_crs``."""
    return graph_from_sentinel_attrs(
        _network_sentinel_attrs(sentinel_feature, purpose="load the routing graph")
    )


def load_network_tables_from_feature(sentinel_feature: Any) -> NetworkTables:
    """Load canonical tables from a ``network`` sentinel feature row."""
    return network_tables_from_sentinel_attrs(
        _network_sentinel_attrs(sentinel_feature, purpose="load network tables")
    )
