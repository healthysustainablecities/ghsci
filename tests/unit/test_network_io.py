"""Tier 2 — ``_network_io`` write/read of the network GeoParquet artifact.

Covers the hardening from the P1 code review: deterministic content-address
bytes, GeoArrow encoding for homogeneous geometry, no-crash on mixed
LineString/MultiLineString edges, and the rebuild round-trip.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import networkx as nx
import pytest
from shapely.geometry import LineString, MultiLineString

from ghsci.loaders.builtins._network_io import load_network_graph, write_network_parquet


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


def _sentinel(nodes: Path, edges: Path) -> SimpleNamespace:
    return SimpleNamespace(
        applied={
            "features": [
                SimpleNamespace(
                    type_slug="network",
                    attributes_json={
                        "nodes_path": str(nodes),
                        "edges_path": str(edges),
                        "target_crs": "EPSG:3857",
                    },
                )
            ]
        }
    )


@pytest.mark.unit
def test_write_is_geoarrow_and_byte_deterministic(tmp_path: Path) -> None:
    import pyarrow.parquet as pq

    g = _graph()
    write_network_parquet(g, tmp_path / "n1.parquet", tmp_path / "e1.parquet")
    write_network_parquet(g, tmp_path / "n2.parquet", tmp_path / "e2.parquet")

    assert (
        pq.read_schema(tmp_path / "n1.parquet")
        .field("geometry")
        .metadata[b"ARROW:extension:name"]
        == b"geoarrow.point"
    )
    assert (
        pq.read_schema(tmp_path / "e1.parquet")
        .field("geometry")
        .metadata[b"ARROW:extension:name"]
        .startswith(b"geoarrow.")
    )
    # Same graph → identical bytes (stable content-address / idempotent landing).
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
def test_round_trip_rebuilds_graph(tmp_path: Path) -> None:
    g = _graph()
    write_network_parquet(g, tmp_path / "n.parquet", tmp_path / "e.parquet")
    graph = load_network_graph(
        _sentinel(tmp_path / "n.parquet", tmp_path / "e.parquet")
    )
    assert graph.number_of_nodes() == g.number_of_nodes()
    assert graph.number_of_edges() == g.number_of_edges()
    assert str(graph.graph["crs"]) == "EPSG:3857"
