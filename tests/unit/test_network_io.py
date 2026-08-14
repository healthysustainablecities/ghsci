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

from ghsci.loaders.builtins._network_result import (
    load_network_graph,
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
    graph = load_network_graph(
        _sentinel(tmp_path / "n.parquet", tmp_path / "e.parquet")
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
def test_load_network_graph_missing_target_crs_raises(tmp_path: Path) -> None:
    """The rebuild path refuses a sentinel without ``target_crs`` instead of
    silently stamping EPSG:3857 onto the graph."""
    g = _graph()
    write_network_parquet(g, tmp_path / "n.parquet", tmp_path / "e.parquet")
    sentinel = _sentinel(
        tmp_path / "n.parquet", tmp_path / "e.parquet", target_crs=None
    )
    with pytest.raises(ValueError, match="target_crs"):
        load_network_graph(sentinel)


@pytest.mark.unit
def test_round_trip_rebuilds_graph(tmp_path: Path) -> None:
    g = _graph()
    write_network_parquet(g, tmp_path / "n.parquet", tmp_path / "e.parquet")
    graph = load_network_graph(
        _sentinel(tmp_path / "n.parquet", tmp_path / "e.parquet")
    )
    assert graph.number_of_nodes() == g.number_of_nodes()
    assert graph.number_of_edges() == g.number_of_edges()
    assert str(graph.graph["crs"]) == "EPSG:3857"
