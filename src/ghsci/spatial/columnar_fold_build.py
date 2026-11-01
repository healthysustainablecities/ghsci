"""The legacy fold, start to finish, on arrays.

:func:`build_columnar_fold` is ``network.py::_build_osmnx_graph`` with
``legacy_fold`` set, without a graph object: the same steps in the same order
(``columnar_fold`` has each of them and the tests compare each with OSMnx), then the
projection and the two tables the network artifact is written from. Its tables are
the ones ``write_network_parquet(graph, ..., highway=True)`` writes for the OSMnx
build, so ``legacy_network_sha256`` is the same.

When the arrays cannot promise OSMnx's exact result it raises
:class:`~ghsci.spatial.columnar_fold.FoldUnsupported`, and the caller builds the
network with OSMnx.
"""

from __future__ import annotations

import gc
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import shapely

from ghsci.spatial.columnar_fold import (
    NO_PATH,
    Bool,
    FoldedStreets,
    FoldGraph,
    build_arcs,
    count_streets,
    fold,
    keep_components,
    largest_component,
    prune,
    simplify,
    truncate_to_polygon,
)
from ghsci.spatial.columnar_network import (
    ColumnarNetworkBuildError,
    NetworkStageCount,
    process_peak_rss_bytes,
    validate_finite_network_tables,
)
from ghsci.spatial.geo import reproject_coordinates
from ghsci.storage.interfaces.osm_network import (
    OsmNetworkReadSpec,
    OsmNetworkReadStats,
    OsmPbfWayReader,
)

STORAGE_CRS = "EPSG:4326"


@dataclass(frozen=True, slots=True)
class ColumnarFoldOptions:
    """What the fold takes from the project's street-network settings."""

    simplify: bool = True
    retain_all: bool = False
    connection_threshold: int | None = None
    dangle_prune_m: float | None = None


@dataclass(slots=True)
class ColumnarFoldResult:
    """The folded network as the artifact is written from it, and what building it did.

    ``nodes`` has ``osmid, x, y, street_count, geometry`` (sorted by ``osmid``) and
    ``edges`` ``u, v, key, length, geometry, highway`` (sorted by ``u, v, key``), both
    in ``target_crs``. ``fold_report`` holds the counts the OSMnx build reports
    (``arcs_read``, ``merged_distinct_ways``, ``streets_folded``, ``edges_pruned``,
    ``nodes_pruned``).
    """

    nodes: gpd.GeoDataFrame
    edges: gpd.GeoDataFrame
    fold_report: dict[str, int]
    read_stats: OsmNetworkReadStats
    stage_counts: dict[str, NetworkStageCount]
    stage_seconds: dict[str, float]
    peak_rss_bytes: int


class _Stages:
    """Wall time and size of each stage, for the telemetry every vector loader keeps."""

    def __init__(self) -> None:
        self.started = self.mark = time.perf_counter()
        self.seconds: dict[str, float] = {}
        self.counts: dict[str, NetworkStageCount] = {}

    def done(self, name: str, graph: FoldGraph | None = None) -> None:
        now = time.perf_counter()
        self.seconds[name] = now - self.mark
        self.mark = now
        if graph is not None:
            self.counts[name] = NetworkStageCount(nodes=graph.nodes, edges=graph.arcs)


def build_columnar_fold(
    *,
    reader: OsmPbfWayReader,
    pbf_path: Path,
    region_polygon: Any,
    guarded_polygon: Any,
    read_spec: OsmNetworkReadSpec,
    target_crs: str,
    options: ColumnarFoldOptions,
) -> ColumnarFoldResult:
    """``_build_osmnx_graph(legacy_fold=...)`` and the artifact's tables, on arrays.

    ``region_polygon`` and ``guarded_polygon`` are in EPSG:4326, the guard being the
    region buffered by the 500 m OSMnx gives its Overpass query. The read is always
    directed, whatever ``read_spec.bidirectional`` says: the fold needs the one-way
    streets as they are.
    """
    stages = _Stages()
    tables = reader.read_ways(
        pbf_path=pbf_path,
        bounds=tuple(float(value) for value in guarded_polygon.bounds),  # type: ignore[arg-type]
        spec=read_spec,
    )
    read_stats = tables.stats
    stages.done("read")
    graph = build_arcs(tables)
    del tables
    stages.done("arcs", graph)

    graph = truncate_to_polygon(graph, guarded_polygon)
    stages.done("guarded_truncated", graph)
    if not options.retain_all:
        graph = largest_component(graph, "guarded")
    stages.done("guarded_component", graph)
    if options.simplify:
        graph = simplify(graph)
    stages.done("simplified", graph)
    # Street counts describe the simplified guarded graph and are taken before the
    # region is cut; the nodes that stay keep theirs.
    graph.street_count = count_streets(graph)
    stages.done("street_counts")

    graph = truncate_to_polygon(graph, region_polygon)
    stages.done("final_truncated", graph)
    if not options.retain_all:
        graph = largest_component(graph, "region")
    if options.connection_threshold is not None:
        graph = keep_components(graph, options.connection_threshold)
    stages.done("final_component", graph)

    streets = fold(graph)
    stages.done("fold")
    folded, keep_node, edges_pruned, nodes_pruned = prune(
        streets, graph.nodes, options.dangle_prune_m
    )
    if not keep_node.any():
        raise ColumnarNetworkBuildError(
            "The dead-end prune removed every street of the network.",
            error_code="osm_network_graph_empty",
        )
    if folded.streets == 0:
        # OSMnx's ``project_graph`` raises "Graph contains no edges" here, which the
        # loader does not catch; this is the same refusal, with a code the user sees.
        raise ColumnarNetworkBuildError(
            "The network has no street.", error_code="osm_network_graph_empty"
        )
    fold_report = {
        "arcs_read": streets.arcs_read,
        "merged_distinct_ways": streets.merged_distinct_ways,
        "streets_folded": streets.streets,
        "edges_pruned": edges_pruned,
        "nodes_pruned": nodes_pruned,
    }
    stages.done("pruned")
    gc.collect()

    nodes, edges = _tables(graph, folded, keep_node, target_crs)
    validate_finite_network_tables(nodes, edges)
    stages.done("tables")
    stages.seconds["total"] = time.perf_counter() - stages.started
    return ColumnarFoldResult(
        nodes=nodes,
        edges=edges,
        fold_report=fold_report,
        read_stats=read_stats,
        stage_counts=stages.counts,
        stage_seconds=stages.seconds,
        peak_rss_bytes=process_peak_rss_bytes(),
    )


def _tables(
    graph: FoldGraph,
    folded: FoldedStreets,
    keep_node: Bool,
    target_crs: str,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """Project the nodes and the vertices of the edges once each and assemble the two
    tables: a simplified edge's geometry is its path in the direction it is stored; an
    edge with nothing between its ends is the straight line between them."""
    assert graph.street_count is not None
    node_x, node_y = reproject_coordinates(
        graph.lon[keep_node],
        graph.lat[keep_node],
        src_crs=STORAGE_CRS,
        dst_crs=target_crs,
    )
    node_ids = graph.node_id[keep_node]
    nodes = gpd.GeoDataFrame(
        {
            "osmid": node_ids,
            "x": node_x,
            "y": node_y,
            "street_count": graph.street_count[keep_node].astype(np.int64),
        },
        geometry=gpd.points_from_xy(node_x, node_y),
        crs=target_crs,
    )

    position = np.cumsum(keep_node) - 1
    a, b = position[folded.a], position[folded.b]
    geometries = np.empty(folded.streets, dtype=object)
    has_path = folded.path != NO_PATH
    if has_path.any():
        path = folded.path[has_path]
        vertices = graph.path_ptr[path + 1] - graph.path_ptr[path]
        first = np.concatenate([[0], np.cumsum(vertices)[:-1]]).astype(np.int64)
        gather = np.repeat(graph.path_ptr[path] - first, vertices) + np.arange(
            int(vertices.sum())
        )
        path_x, path_y = reproject_coordinates(
            graph.path_lon[gather],
            graph.path_lat[gather],
            src_crs=STORAGE_CRS,
            dst_crs=target_crs,
        )
        geometries[has_path] = shapely.linestrings(
            np.column_stack([path_x, path_y]),
            indices=np.repeat(np.arange(path.shape[0]), vertices),
        )
    straight = ~has_path
    if straight.any():
        ends = np.empty((int(straight.sum()) * 2, 2), dtype=np.float64)
        ends[0::2, 0], ends[0::2, 1] = node_x[a[straight]], node_y[a[straight]]
        ends[1::2, 0], ends[1::2, 1] = node_x[b[straight]], node_y[b[straight]]
        geometries[straight] = shapely.linestrings(
            ends, indices=np.repeat(np.arange(int(straight.sum())), 2)
        )
    edges = gpd.GeoDataFrame(
        {
            "u": graph.node_id[folded.a],
            "v": graph.node_id[folded.b],
            "key": folded.key,
            "length": folded.length,
            "highway": np.asarray(graph.highway_values, dtype=object)[folded.highway],
        },
        geometry=geometries,
        crs=target_crs,
    )
    return nodes, edges
