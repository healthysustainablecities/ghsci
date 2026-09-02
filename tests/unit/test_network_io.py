"""Tier 2 — ``_network_io`` write/read of the network GeoParquet artifact.

Covers the hardening from the P1 code review: deterministic content-address
bytes, GeoArrow encoding for homogeneous geometry, no-crash on mixed
LineString/MultiLineString edges, and the rebuild round-trip.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import networkx as nx
import pytest
from shapely.geometry import LineString, MultiLineString

from ghsci.indicators.builtins._accessibility_core import (
    _build_edge_index,
    _build_edge_index_tables,
    _build_rx_network,
    _build_rx_network_tables,
)
from ghsci.indicators.builtins.accessibility import _intersection_points
from ghsci.loaders.builtins._network_result import (
    load_network_tables,
    read_network_target_crs,
)
from ghsci.spatial.network_io import (
    network_crs,
    write_network_parquet,
    write_network_tables_parquet,
)


def _graph(*, mixed: bool = False) -> nx.MultiDiGraph:
    g = nx.MultiDiGraph(crs="EPSG:3857")
    for n, (x, y) in {1: (0, 0), 2: (10, 0), 3: (10, 10), 4: (0, 10)}.items():
        g.add_node(n, x=float(x), y=float(y), street_count=3)

    def edge(a: int, b: int, geom: LineString) -> None:
        g.add_edge(a, b, 0, length=geom.length, geometry=geom, osmid=a * 10 + b)

    edge(1, 2, LineString([(0, 0), (10, 0)]))
    edge(2, 3, LineString([(10, 0), (10, 10)]))
    edge(3, 4, LineString([(10, 10), (0, 10)]))
    edge(4, 1, LineString([(0, 10), (0, 0)]))
    if mixed:
        # The osmnx consolidate_intersections artifact: a MultiLineString edge
        # alongside LineStrings. Must not crash the GeoArrow write.
        g.add_edge(
            1,
            3,
            0,
            length=20.0,
            geometry=MultiLineString([[(0, 0), (5, 5)], [(5, 5), (10, 10)]]),
            osmid=999,
        )
    return g


def _sentinel(
    nodes: Path, edges: Path, *, target_crs: str | None = "EPSG:3857"
) -> SimpleNamespace:
    attrs: dict[str, str] = {"nodes_path": str(nodes), "edges_path": str(edges)}
    if target_crs is not None:
        attrs["target_crs"] = target_crs
    return SimpleNamespace(
        applied={
            "features": [SimpleNamespace(type_slug="network", attributes_json=attrs)]
        }
    )


def _graph_from_parquet(nodes_path: Path, edges_path: Path, target_crs: str) -> object:
    """Rebuild an osmnx graph from a written artifact — TEST-ONLY.

    Production no longer reads networks as graphs (the legacy walk is gone, and
    the accessibility indicators read canonical tables), so this lives here
    rather than in `network_io`: it exists purely as the oracle the table
    reader is checked against, and shipping it would be dead code.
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


@pytest.mark.unit
def test_write_is_geoarrow_and_byte_deterministic(tmp_path: Path) -> None:
    import pyarrow.parquet as pq

    g = _graph()
    write_network_parquet(g, tmp_path / "n1.parquet", tmp_path / "e1.parquet")
    write_network_parquet(g, tmp_path / "n2.parquet", tmp_path / "e2.parquet")

    # Register logical GeoArrow extension types before inspection. PyArrow then
    # consumes field-level extension metadata into the type; the GeoParquet schema
    # metadata below must remain authoritative and order-independent.
    importlib.import_module("geoarrow.pyarrow")
    node_geo = json.loads(pq.read_schema(tmp_path / "n1.parquet").metadata[b"geo"])
    edge_geo = json.loads(pq.read_schema(tmp_path / "e1.parquet").metadata[b"geo"])
    assert node_geo["columns"]["geometry"]["encoding"] == "point"
    assert edge_geo["columns"]["geometry"]["encoding"] == "linestring"
    # Same graph → identical bytes (stable content-address / idempotent landing).
    assert (tmp_path / "n1.parquet").read_bytes() == (
        tmp_path / "n2.parquet"
    ).read_bytes()
    assert (tmp_path / "e1.parquet").read_bytes() == (
        tmp_path / "e2.parquet"
    ).read_bytes()


@pytest.mark.unit
def test_columnar_table_writer_is_schema_bounded_and_deterministic(
    tmp_path: Path,
) -> None:
    import osmnx as ox

    nodes, edges = ox.graph_to_gdfs(_graph())
    nodes = nodes.reset_index()[["osmid", "x", "y", "street_count", "geometry"]]
    edges = edges.reset_index()[["u", "v", "key", "length", "geometry"]]
    write_network_tables_parquet(
        nodes, edges, tmp_path / "n1.parquet", tmp_path / "e1.parquet"
    )
    write_network_tables_parquet(
        nodes.sample(frac=1),
        edges.sample(frac=1),
        tmp_path / "n2.parquet",
        tmp_path / "e2.parquet",
    )
    assert (tmp_path / "n1.parquet").read_bytes() == (
        tmp_path / "n2.parquet"
    ).read_bytes()
    assert (tmp_path / "e1.parquet").read_bytes() == (
        tmp_path / "e2.parquet"
    ).read_bytes()


@pytest.mark.unit
def test_mixed_geometry_edges_do_not_crash(tmp_path: Path) -> None:
    """A MultiLineString edge (consolidate_intersections artifact) must persist
    without raising — GeoArrow promotes/encodes it, or we fall back to WKB."""
    g = _graph(mixed=True)
    write_network_parquet(g, tmp_path / "n.parquet", tmp_path / "e.parquet")
    graph = _graph_from_parquet(
        tmp_path / "n.parquet", tmp_path / "e.parquet", "EPSG:3857"
    )
    assert graph.number_of_nodes() == 4
    assert graph.number_of_edges() == 5


@pytest.mark.unit
def test_write_refuses_non_finite_edge_geometry(tmp_path: Path) -> None:
    """Residual-1 guard: nodes are finite but an EDGE geometry overflowed to inf
    (e.g. the edge-reprojection heuristic treating metres as degrees). A node-only
    check would miss it, so the writer validates the actual edge bytes and refuses —
    a persisted inf network renders as the disconnected fragments we're preventing."""
    g = _graph()
    g.add_edge(
        1,
        3,
        0,
        length=1.0,
        geometry=LineString([(0.0, 0.0), (float("inf"), float("inf"))]),
        osmid=1313,
    )
    n_path, e_path = tmp_path / "n.parquet", tmp_path / "e.parquet"
    with pytest.raises(ValueError, match="non-finite"):
        write_network_parquet(g, n_path, e_path)
    # Refused before any write — no partial artifact left behind.
    assert not n_path.exists() and not e_path.exists()


@pytest.mark.unit
def test_read_network_target_crs_reads_sentinel() -> None:
    result = _sentinel(Path("n.parquet"), Path("e.parquet"), target_crs="EPSG:32628")
    assert read_network_target_crs(result) == "EPSG:32628"


@pytest.mark.unit
def test_read_network_target_crs_missing_sentinel_raises() -> None:
    with pytest.raises(ValueError, match="no sentinel feature"):
        read_network_target_crs(SimpleNamespace(applied={"features": []}))


@pytest.mark.unit
def test_read_network_target_crs_missing_crs_raises_not_falls_back() -> None:
    """A sentinel without ``target_crs`` (older NetworkLoader artifact) must
    fail loud — the prior silent EPSG:3857 fallback made every downstream
    spatial intersect match nothing (sample_point CRS gotcha)."""
    result = _sentinel(Path("n.parquet"), Path("e.parquet"), target_crs=None)
    with pytest.raises(ValueError, match="target_crs"):
        read_network_target_crs(result)


@pytest.mark.unit
def test_network_crs_missing_graph_attr_raises_not_falls_back() -> None:
    import networkx as nx

    with pytest.raises(ValueError, match="no 'crs' attribute"):
        network_crs(nx.MultiDiGraph())
    assert network_crs(nx.MultiDiGraph(crs="EPSG:32628")) == "EPSG:32628"


@pytest.mark.unit
def test_reader_refuses_a_sentinel_without_target_crs(tmp_path: Path) -> None:
    """The read path refuses a sentinel without ``target_crs`` instead of
    silently stamping EPSG:3857 onto the tables."""
    g = _graph()
    write_network_parquet(g, tmp_path / "n.parquet", tmp_path / "e.parquet")
    sentinel = _sentinel(
        tmp_path / "n.parquet", tmp_path / "e.parquet", target_crs=None
    )
    with pytest.raises(ValueError, match="target_crs"):
        load_network_tables(sentinel)


@pytest.mark.unit
def test_round_trip_rebuilds_graph(tmp_path: Path) -> None:
    g = _graph()
    write_network_parquet(g, tmp_path / "n.parquet", tmp_path / "e.parquet")
    graph = _graph_from_parquet(
        tmp_path / "n.parquet", tmp_path / "e.parquet", "EPSG:3857"
    )
    assert graph.number_of_nodes() == g.number_of_nodes()
    assert graph.number_of_edges() == g.number_of_edges()
    assert str(graph.graph["crs"]) == "EPSG:3857"


@pytest.mark.unit
def test_table_native_reader_omits_redundant_node_geometry(tmp_path: Path) -> None:
    """Routing consumers need node x/y, not a second shapely Point per node."""
    g = _graph()
    write_network_parquet(g, tmp_path / "n.parquet", tmp_path / "e.parquet")

    tables = load_network_tables(
        _sentinel(tmp_path / "n.parquet", tmp_path / "e.parquet")
    )

    assert list(tables.nodes.columns) == ["osmid", "x", "y", "street_count"]
    assert list(tables.edges.columns) == ["u", "v", "key", "length", "geometry"]
    assert tables.target_crs == "EPSG:3857"


@pytest.mark.unit
def test_table_native_routing_is_semantically_identical_to_graph_adapter(
    tmp_path: Path,
) -> None:
    """The production adapter must preserve every routing/index primitive."""
    g = _graph()
    write_network_parquet(g, tmp_path / "n.parquet", tmp_path / "e.parquet")
    result = _sentinel(tmp_path / "n.parquet", tmp_path / "e.parquet")
    graph = _graph_from_parquet(
        tmp_path / "n.parquet", tmp_path / "e.parquet", "EPSG:3857"
    )
    tables = load_network_tables(result)

    graph_rx, graph_tree, graph_ids = _build_rx_network(graph)
    table_rx, table_tree, table_ids = _build_rx_network_tables(tables)
    graph_edges = _build_edge_index(graph, graph_ids)
    table_edges = _build_edge_index_tables(tables, table_ids)

    assert table_ids == graph_ids
    assert table_rx.weighted_edge_list() == graph_rx.weighted_edge_list()
    assert table_tree.data.tolist() == graph_tree.data.tolist()
    assert table_edges.endpoints == graph_edges.endpoints
    assert table_edges.lengths == graph_edges.lengths
    assert [geom.wkb_hex for geom in table_edges.geoms] == [
        geom.wkb_hex for geom in graph_edges.geoms
    ]


@pytest.mark.unit
def test_table_native_intersection_clusters_match_osmnx(tmp_path: Path) -> None:
    """The geometric consolidation stays scientifically identical to OSMnx."""
    g = _graph()
    write_network_parquet(g, tmp_path / "n.parquet", tmp_path / "e.parquet")
    result = _sentinel(tmp_path / "n.parquet", tmp_path / "e.parquet")
    graph = _graph_from_parquet(
        tmp_path / "n.parquet", tmp_path / "e.parquet", "EPSG:3857"
    )
    tables = load_network_tables(result)
    graph_rx, graph_tree, _ = _build_rx_network(graph)
    table_rx, table_tree, _ = _build_rx_network_tables(tables)

    graph_points = _intersection_points(
        rx_graph=graph_rx,
        kdtree=graph_tree,
        intersection_count_tolerance_m=3.0,
        graph=graph,
    )
    table_points = _intersection_points(
        rx_graph=table_rx,
        kdtree=table_tree,
        intersection_count_tolerance_m=3.0,
        graph=tables,
    )

    # GEOS may start an otherwise identical circular ring at a different
    # vertex, leaving harmless ~1e-16 centroid noise. Pair spatially (rounded
    # coordinate key) before the approximate numeric comparison.
    def spatial_key(point: tuple[float, float]) -> tuple[float, float]:
        return (round(float(point[0]), 9), round(float(point[1]), 9))

    table_sorted = sorted(map(tuple, table_points), key=spatial_key)
    graph_sorted = sorted(map(tuple, graph_points), key=spatial_key)
    assert len(table_sorted) == len(graph_sorted)
    for table_point, graph_point in zip(table_sorted, graph_sorted, strict=True):
        assert table_point == pytest.approx(graph_point)


# ---- require_bidirectional_profile (fail-closed directed-profile guard) ----


def test_bidirectional_guard_passes_pedestrian_and_legacy_sentinels() -> None:
    from ghsci.spatial.network_io import require_bidirectional_profile

    require_bidirectional_profile({})  # pre-profile artifact
    require_bidirectional_profile({"profile": "ghsci_pedestrian"})
    require_bidirectional_profile(
        {"profile": "cycling", "profile_bidirectional": True}
    )  # explicit flag wins over the name


def test_bidirectional_guard_rejects_directed_profiles() -> None:
    from ghsci.spatial.network_io import require_bidirectional_profile

    with pytest.raises(ValueError, match="DIRECTED profile 'cycling'"):
        require_bidirectional_profile(
            {"profile": "cycling", "profile_bidirectional": False}
        )
    # Profile-era sentinel without the explicit flag: resolved by name.
    with pytest.raises(ValueError, match="DIRECTED profile 'driving'"):
        require_bidirectional_profile({"profile": "driving"})
