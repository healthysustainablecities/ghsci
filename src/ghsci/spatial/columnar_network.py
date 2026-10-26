"""Backend-neutral, graph-free street-network construction.

The core consumes minimal directed tables through ``OsmPbfNetworkReader`` and
never imports DuckDB. It preserves the current OSMnx scientific operation order
while avoiding Python graph-object allocation in the build path.
"""

from __future__ import annotations

import gc
import hashlib
import math
import resource
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from ghsci.spatial.network_versions import COLUMNAR_NETWORK_BUILDER_VERSION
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
from ghsci.storage.interfaces.osm_network import (
    OsmNetworkReadSpec,
    OsmNetworkReadStats,
    OsmPbfNetworkReader,
)


class ColumnarNetworkBuildError(ValueError):
    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.error_code = error_code


@dataclass(frozen=True, slots=True)
class ColumnarNetworkOptions:
    simplify: bool = True
    retain_all: bool = False
    connection_threshold: int | None = None
    component_min_nodes: int | None = None
    """Methodology v1 final-stage component policy: keep every weakly
    connected component with at least this many nodes instead of the largest
    one only. A ferry-severed district or a footpath network detached from
    the drivable grid is real; a six-node parking-lot fragment is an artifact.
    ``None`` = legacy largest-only (when ``retain_all`` is False). The guarded
    stage keeps its largest-only pass either way — it protects the
    simplifier, not the science."""
    edge_intersection_truncation: bool = False
    """Methodology v1 AOI truncation: keep every edge whose GEOMETRY intersects
    the region, with both endpoints retained as boundary nodes, instead of
    requiring both endpoints inside (which severed every street crossing the
    boundary and then manufactured the fragments the component pass
    deleted)."""

    def __post_init__(self) -> None:
        if self.connection_threshold is not None and self.connection_threshold < 1:
            raise ValueError("connection_threshold must be positive")
        if self.component_min_nodes is not None and self.component_min_nodes < 1:
            raise ValueError("component_min_nodes must be positive")


@dataclass(frozen=True, slots=True)
class NetworkStageCount:
    nodes: int
    edges: int


@dataclass(slots=True)
class ColumnarNetworkResult:
    nodes: gpd.GeoDataFrame
    edges: gpd.GeoDataFrame
    read_stats: OsmNetworkReadStats
    stage_counts: dict[str, NetworkStageCount]
    stage_seconds: dict[str, float]
    peak_rss_bytes: int


def process_peak_rss_bytes() -> int:
    peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return peak if sys.platform == "darwin" else peak * 1024


def _validate_tables(nodes: Any, edges: Any) -> None:
    node_columns = {"id", "street_count", "geometry"}
    edge_columns = {"u", "v", "length", "geometry"}
    if not isinstance(nodes, gpd.GeoDataFrame) or not node_columns.issubset(nodes):
        raise ColumnarNetworkBuildError(
            f"PBF reader node table must contain {sorted(node_columns)}.",
            error_code="osm_network_reader_contract_invalid",
        )
    if not isinstance(edges, gpd.GeoDataFrame) or not edge_columns.issubset(edges):
        raise ColumnarNetworkBuildError(
            f"PBF reader edge table must contain {sorted(edge_columns)}.",
            error_code="osm_network_reader_contract_invalid",
        )
    if nodes.crs is None or edges.crs is None:
        raise ColumnarNetworkBuildError(
            "PBF reader network tables must declare a CRS.",
            error_code="osm_network_reader_contract_invalid",
        )
    if str(nodes.crs) != str(edges.crs):
        raise ColumnarNetworkBuildError(
            "PBF reader node and edge tables have different CRSs.",
            error_code="osm_network_reader_contract_invalid",
        )
    if nodes["id"].duplicated().any():
        raise ColumnarNetworkBuildError(
            "PBF reader returned duplicate node IDs.",
            error_code="osm_network_reader_contract_invalid",
        )
    node_ids = set(nodes["id"].tolist())
    if not edges["u"].isin(node_ids).all() or not edges["v"].isin(node_ids).all():
        raise ColumnarNetworkBuildError(
            "PBF reader returned an edge with a missing endpoint.",
            error_code="osm_incomplete_way_references",
        )


def _component_labels(
    nodes: gpd.GeoDataFrame, edges: gpd.GeoDataFrame
) -> tuple[np.ndarray, np.ndarray]:
    node_ids = nodes["id"].to_numpy(dtype=np.int64)
    positions = pd.Series(np.arange(len(node_ids), dtype=np.int64), index=node_ids)
    u = positions.reindex(edges["u"]).to_numpy(dtype=np.int64)
    v = positions.reindex(edges["v"]).to_numpy(dtype=np.int64)
    adjacency = coo_matrix(
        (np.ones(len(u), dtype=np.uint8), (u, v)),
        shape=(len(node_ids), len(node_ids)),
    ).tocsr()
    _, labels = connected_components(adjacency, directed=False)
    return node_ids, labels


def _filter_components(
    nodes: gpd.GeoDataFrame,
    edges: gpd.GeoDataFrame,
    *,
    largest_only: bool,
    minimum_size: int | None = None,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    if nodes.empty or edges.empty:
        raise ColumnarNetworkBuildError(
            "No routable network edges remain.",
            error_code="osm_network_graph_empty",
        )
    node_ids, labels = _component_labels(nodes, edges)
    sizes = np.bincount(labels)
    if largest_only:
        keep_label = int(np.argmax(sizes))
        keep_mask = labels == keep_label
    elif minimum_size is not None:
        keep_mask = sizes[labels] >= minimum_size
    else:
        return nodes, edges
    kept = set(node_ids[keep_mask].tolist())
    if not kept:
        raise ColumnarNetworkBuildError(
            "Network component filtering removed every node.",
            error_code="osm_network_graph_empty",
        )
    return (
        nodes[nodes["id"].isin(kept)].reset_index(drop=True),
        edges[edges["u"].isin(kept) & edges["v"].isin(kept)].reset_index(drop=True),
    )


def _truncate_polygon(
    nodes: gpd.GeoDataFrame,
    edges: gpd.GeoDataFrame,
    polygon: Any,
    *,
    edge_intersection: bool = False,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    if edge_intersection:
        # v1: an edge that crosses the region belongs to it; its outside
        # endpoint stays as a boundary node so the crossing street is routable
        # up to (and across) the line. Origins/outputs are clipped to the
        # analysis region downstream, so boundary nodes never become results.
        kept_edges = edges[edges.geometry.intersects(polygon)].reset_index(drop=True)
        kept = set(kept_edges["u"].tolist()) | set(kept_edges["v"].tolist())
        kept_nodes = nodes[nodes["id"].isin(kept)].reset_index(drop=True)
    else:
        kept_nodes = nodes[nodes.geometry.intersects(polygon)].reset_index(drop=True)
        kept = set(kept_nodes["id"].tolist())
        kept_edges = edges[edges["u"].isin(kept) & edges["v"].isin(kept)].reset_index(
            drop=True
        )
    if kept_nodes.empty or kept_edges.empty:
        raise ColumnarNetworkBuildError(
            "No selected OSM network falls inside the analysis region.",
            error_code="osm_network_graph_empty",
        )
    return kept_nodes, kept_edges


def _canonicalize_edges(edges: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    canonical = edges[["u", "v", "length", "geometry"]].copy()
    tie = canonical.duplicated(["u", "v", "length"], keep=False)
    canonical["_tie"] = ""
    if tie.any():
        canonical.loc[tie, "_tie"] = canonical.loc[tie].geometry.to_wkb(hex=True)
    canonical = canonical.sort_values(
        ["u", "v", "length", "_tie"], kind="stable"
    ).reset_index(drop=True)
    canonical["key"] = canonical.groupby(["u", "v"], sort=False).cumcount()
    return gpd.GeoDataFrame(
        canonical[["u", "v", "key", "length", "geometry"]],
        geometry="geometry",
        crs=edges.crs,
    )


def _street_counts_from_directed_edges(edges: gpd.GeoDataFrame) -> pd.Series:
    """Reproduce OSMnx's undirected-view street count without a graph object.

    OSMnx assigns edge keys independently in each direction, then counts the
    keys visible through ``MultiDiGraph.to_undirected(as_view=True)``. Thus an
    unordered endpoint pair contributes the larger of its two directional
    multiplicities. A self-loop contributes twice, as it does when OSMnx
    flattens the retained ``(u, u)`` tuple.
    """

    u = edges["u"].to_numpy(dtype=np.int64)
    v = edges["v"].to_numpy(dtype=np.int64)
    directed = pd.DataFrame(
        {
            "low": np.minimum(u, v),
            "high": np.maximum(u, v),
            "forward": u <= v,
        }
    )
    undirected = (
        directed.groupby(["low", "high", "forward"], sort=False)
        .size()
        .groupby(["low", "high"], sort=False)
        .max()
        .rename("count")
        .reset_index()
    )
    # OSMnx converts all self-loop edges to keyless ``(u, u)`` tuples and
    # places them in a set before counting. Consequently any number of loop
    # edge keys at one node represents one physical loop (two incidences).
    undirected.loc[undirected["low"] == undirected["high"], "count"] = 1
    incident = pd.concat(
        [
            undirected[["low", "count"]].rename(columns={"low": "node"}),
            undirected[["high", "count"]].rename(columns={"high": "node"}),
        ],
        ignore_index=True,
    )
    return incident.groupby("node", sort=False)["count"].sum()


def build_columnar_network(
    *,
    reader: OsmPbfNetworkReader,
    pbf_path: Path,
    region_polygon: Any,
    guarded_polygon: Any,
    read_spec: OsmNetworkReadSpec,
    target_crs: str,
    options: ColumnarNetworkOptions | None = None,
) -> ColumnarNetworkResult:
    options = options or ColumnarNetworkOptions()
    stage_seconds: dict[str, float] = {}
    build_started = time.perf_counter()
    stage_started = build_started
    raw = reader.read(
        pbf_path=pbf_path,
        guarded_polygon=guarded_polygon,
        spec=read_spec,
    )
    stage_seconds["pbf_read"] = time.perf_counter() - stage_started
    nodes = raw.nodes
    edges = raw.edges
    read_stats = raw.stats
    del raw
    stage_started = time.perf_counter()
    _validate_tables(nodes, edges)
    stage_seconds["validate"] = time.perf_counter() - stage_started
    stages = {"guarded_raw": NetworkStageCount(nodes=len(nodes), edges=len(edges))}

    if not options.retain_all:
        stage_started = time.perf_counter()
        nodes, edges = _filter_components(nodes, edges, largest_only=True)
        stage_seconds["guarded_component"] = time.perf_counter() - stage_started
    else:
        stage_seconds["guarded_component"] = 0.0
    stages["guarded_component"] = NetworkStageCount(nodes=len(nodes), edges=len(edges))

    if options.simplify:
        try:
            from pyrosm.graph_simplify import simplify_graph
        except ImportError as exc:  # pragma: no cover - packaging gate catches this
            raise ColumnarNetworkBuildError(
                "The columnar network backend requires pyrosm 0.13 or newer.",
                error_code="columnar_simplifier_unavailable",
            ) from exc
        stage_started = time.perf_counter()
        nodes, edges = simplify_graph(nodes, edges)
        stage_seconds["simplify"] = time.perf_counter() - stage_started
    else:
        stage_seconds["simplify"] = 0.0
    stages["guarded_simplified"] = NetworkStageCount(nodes=len(nodes), edges=len(edges))
    # Match the deployed OSMnx operation order: street counts describe the
    # simplified guarded graph and are attached before final-region truncation.
    street_counts = _street_counts_from_directed_edges(edges)
    nodes["street_count"] = (
        street_counts.reindex(nodes["id"]).fillna(0).to_numpy(dtype=np.int64)
    )
    stage_started = time.perf_counter()
    nodes, edges = _truncate_polygon(
        nodes,
        edges,
        region_polygon,
        edge_intersection=options.edge_intersection_truncation,
    )
    stage_seconds["truncate"] = time.perf_counter() - stage_started
    stages["final_truncated"] = NetworkStageCount(nodes=len(nodes), edges=len(edges))
    stage_started = time.perf_counter()
    if options.component_min_nodes is not None:
        # v1: size-threshold retention replaces the second largest-only pass.
        nodes, edges = _filter_components(
            nodes, edges, largest_only=False, minimum_size=options.component_min_nodes
        )
    elif not options.retain_all:
        nodes, edges = _filter_components(nodes, edges, largest_only=True)
    if options.connection_threshold is not None:
        nodes, edges = _filter_components(
            nodes,
            edges,
            largest_only=False,
            minimum_size=options.connection_threshold,
        )
    stage_seconds["final_component"] = time.perf_counter() - stage_started
    stages["final_component"] = NetworkStageCount(nodes=len(nodes), edges=len(edges))

    gc.collect()

    stage_started = time.perf_counter()
    nodes = nodes.to_crs(target_crs)
    edges = edges.to_crs(target_crs)
    stage_seconds["project"] = time.perf_counter() - stage_started
    stage_started = time.perf_counter()
    nodes = nodes.rename(columns={"id": "osmid"})
    nodes["x"] = nodes.geometry.x
    nodes["y"] = nodes.geometry.y
    nodes = nodes[["osmid", "x", "y", "street_count", "geometry"]].sort_values("osmid")
    edges = _canonicalize_edges(edges)
    validate_finite_network_tables(nodes, edges)
    stage_seconds["canonicalize"] = time.perf_counter() - stage_started
    stage_seconds["total"] = time.perf_counter() - build_started
    return ColumnarNetworkResult(
        nodes=nodes.reset_index(drop=True),
        edges=edges,
        read_stats=read_stats,
        stage_counts=stages,
        stage_seconds=stage_seconds,
        peak_rss_bytes=process_peak_rss_bytes(),
    )


def semantic_network_tables_sha256(
    nodes: gpd.GeoDataFrame, edges: gpd.GeoDataFrame
) -> str:
    """Hash scientific content independently of incidental parallel-edge keys.

    Per node in id order: ``str(osmid)``, NUL, ``struct.pack("!ddq", x, y,
    street_count)``, the WKB's length (``"!Q"``) and the WKB; per edge in
    canonical order: ``str(u)``, NUL, ``str(v)``, NUL, ``"!d"`` length, the WKB's
    length and the WKB. Those bytes are the network's cache identity; they are
    built a column at a time (``table_digest``), the same bytes the row loop fed
    ``hashlib``."""

    def node_fields(rows: Any) -> list[Field]:
        geometry = wkb_bytes(rows["geometry"])
        return [
            text_bytes(rows["osmid"]),
            b"\0",
            packed_bytes(
                len(rows),
                (">f8", real_numbers(rows["x"])),
                (">f8", real_numbers(rows["y"])),
                (">i8", whole_numbers(rows["street_count"])),
                (">u8", byte_lengths(geometry)),
            ),
            geometry,
        ]

    def edge_fields(rows: Any) -> list[Field]:
        geometry = wkb_bytes(rows["geometry"])
        return [
            text_bytes(rows["u"]),
            b"\0",
            text_bytes(rows["v"]),
            b"\0",
            packed_bytes(
                len(rows),
                (">f8", real_numbers(rows["length"])),
                (">u8", byte_lengths(geometry)),
            ),
            geometry,
        ]

    digest = hashlib.sha256()
    digest.update(b"network-v1\0nodes\0")
    update_rows(digest, nodes.sort_values("osmid"), node_fields)
    digest.update(b"\0edges\0")
    update_rows(digest, _canonicalize_edges(edges), edge_fields)
    return digest.hexdigest()


def columnar_manifest(result: ColumnarNetworkResult) -> dict[str, Any]:
    return {
        "network_builder_version": COLUMNAR_NETWORK_BUILDER_VERSION,
        "n_nodes": len(result.nodes),
        "n_edges": len(result.edges),
        "semantic_network_sha256": semantic_network_tables_sha256(
            result.nodes, result.edges
        ),
        "read_stats": asdict(result.read_stats),
        "stage_counts": {
            name: asdict(count) for name, count in result.stage_counts.items()
        },
        "stage_seconds": dict(sorted(result.stage_seconds.items())),
        "peak_rss_bytes": result.peak_rss_bytes,
    }


def validate_finite_network_tables(
    nodes: gpd.GeoDataFrame, edges: gpd.GeoDataFrame
) -> None:
    for label, frame in (("nodes", nodes), ("edges", edges)):
        if len(frame) and not all(math.isfinite(value) for value in frame.total_bounds):
            raise ColumnarNetworkBuildError(
                f"Columnar network {label} contain non-finite coordinates.",
                error_code="network_projection_invalid",
            )


__all__ = [
    "COLUMNAR_NETWORK_BUILDER_VERSION",
    "ColumnarNetworkBuildError",
    "ColumnarNetworkOptions",
    "ColumnarNetworkResult",
    "NetworkStageCount",
    "build_columnar_network",
    "columnar_manifest",
    "process_peak_rss_bytes",
    "semantic_network_tables_sha256",
    "validate_finite_network_tables",
]
