"""Tier 2 — the network digests are part of cache identity, so their bytes are fixed.

``semantic_network_tables_sha256`` (the columnar build) and ``legacy_network_sha256``
(the legacy fold) name a network in its ``meta.json`` and in the sentinel every
indicator reads. They used to be computed one row at a time. Whatever computes them
now must produce the hex the row-by-row code did, or every cached network and every
indicator result downstream of it would read as changed. The row-by-row code is kept
here, verbatim, as the oracle.
"""

from __future__ import annotations

import hashlib
import struct
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import shapely
from shapely.geometry import LineString, Point

import ghsci.spatial.table_digest as table_digest
from ghsci.loaders.builtins._legacy_network import legacy_network_sha256
from ghsci.spatial.columnar_network import (
    _canonicalize_edges,
    semantic_network_tables_sha256,
)

pytestmark = pytest.mark.unit


def _row_by_row_semantic(nodes: Any, edges: Any) -> str:
    """``semantic_network_tables_sha256`` as it was, one row at a time."""
    digest = hashlib.sha256()
    digest.update(b"network-v1\0nodes\0")
    for row in nodes.sort_values("osmid").itertuples(index=False):
        digest.update(str(row.osmid).encode())
        digest.update(b"\0")
        digest.update(struct.pack("!ddq", float(row.x), float(row.y), row.street_count))
        geometry = row.geometry.wkb
        digest.update(struct.pack("!Q", len(geometry)))
        digest.update(geometry)
    digest.update(b"\0edges\0")
    canonical = _canonicalize_edges(edges)
    for row in canonical.itertuples(index=False):
        digest.update(str(row.u).encode())
        digest.update(b"\0")
        digest.update(str(row.v).encode())
        digest.update(b"\0")
        digest.update(struct.pack("!d", float(row.length)))
        geometry = row.geometry.wkb
        digest.update(struct.pack("!Q", len(geometry)))
        digest.update(geometry)
    return digest.hexdigest()


def _row_by_row_legacy(nodes: Any, edges: Any) -> str:
    """``legacy_network_sha256`` as it was, one row at a time."""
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


def _fixture() -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """A small network in exact binary coordinates: two parallel arcs with the same
    ends and length (the geometry breaks the tie), a one-way arc, a loop."""
    xy = {7: (0.0, 0.0), 3: (64.0, 0.0), 11: (64.0, 32.0), 5: (-16.5, 8.25)}
    nodes = gpd.GeoDataFrame(
        {
            "osmid": list(xy),
            "x": [p[0] for p in xy.values()],
            "y": [p[1] for p in xy.values()],
            "street_count": [3, 3, 2, 1],
        },
        geometry=[Point(p) for p in xy.values()],
        crs="EPSG:3857",
    )
    rows = [
        (7, 3, 64.0, [(0.0, 0.0), (64.0, 0.0)]),
        (3, 7, 64.0, [(64.0, 0.0), (0.0, 0.0)]),
        (7, 3, 80.0, [(0.0, 0.0), (32.0, 16.0), (64.0, 0.0)]),
        (7, 3, 80.0, [(0.0, 0.0), (32.0, -16.0), (64.0, 0.0)]),
        (3, 11, 32.0, [(64.0, 0.0), (64.0, 32.0)]),
        (11, 11, 50.5, [(64.0, 32.0), (70.0, 40.0), (60.0, 40.0), (64.0, 32.0)]),
        (5, 7, 18.5, [(-16.5, 8.25), (0.0, 0.0)]),
    ]
    edges = gpd.GeoDataFrame(
        {
            "u": [r[0] for r in rows],
            "v": [r[1] for r in rows],
            "key": [0, 0, 1, 2, 0, 0, 0],
            "length": [r[2] for r in rows],
            "highway": [
                "residential",
                "residential",
                "footway|path",
                None,
                "steps",
                "residential",
                "service",
            ],
        },
        geometry=[LineString(r[3]) for r in rows],
        crs="EPSG:3857",
    )
    return nodes, edges


def test_the_digests_of_a_fixture_network_are_pinned() -> None:
    """The hex itself, from exact coordinates, so it holds on every platform."""
    nodes, edges = _fixture()

    assert semantic_network_tables_sha256(nodes, edges) == (
        "1b35dc0774337f6d162fec0a88a0d2dc75adfe94ad49a119478e5cb8c60049e2"
    )
    assert legacy_network_sha256(nodes, edges) == (
        "77b3dca9a95fe4a93c495aeec5b6f9cbd8ecb6955c77cdd8d34ae758d69a0d7a"
    )


def _random_network(seed: int, n_nodes: int = 60) -> tuple[Any, Any]:
    """Ids from all over int64, coordinates and lengths with signed zeros, NaN and
    infinities, parallel arcs that tie on ends and length, lines of any length, and
    a few 3D lines (WKB carries the dimension)."""
    rng = np.random.default_rng(seed)
    ids = rng.choice(
        np.array(
            [-(2**63), -1, 0, 1, 9, 10, 99, 2**31, 2**53 + 1, 2**63 - 1]
            + rng.integers(-(10**12), 10**12, size=n_nodes).tolist(),
            dtype=np.int64,
        ),
        size=n_nodes,
        replace=False,
    )
    special = np.array([0.0, -0.0, np.nan, np.inf, -np.inf, 5e-324, 1e308])
    x = np.where(
        rng.random(n_nodes) < 0.1,
        rng.choice(special, n_nodes),
        rng.normal(0, 1e5, n_nodes),
    )
    y = rng.normal(0, 1e5, n_nodes)
    nodes = gpd.GeoDataFrame(
        {
            "osmid": ids,
            "x": x,
            "y": y,
            "street_count": rng.integers(0, 6, n_nodes),
        },
        geometry=shapely.points(np.column_stack([x, y])),
        crs="EPSG:3857",
    )
    n_edges = 3 * n_nodes
    u = rng.choice(ids, n_edges)
    v = rng.choice(ids, n_edges)
    length = np.round(rng.uniform(0, 300, n_edges), 1)
    length[rng.random(n_edges) < 0.05] = rng.choice(special, 1)[0]
    # Ties on (u, v, length): the canonical order falls back to the geometry.
    u[-8:], v[-8:], length[-8:] = u[0], v[0], length[0]
    lines = []
    for _ in range(n_edges):
        k = int(rng.integers(2, 12))
        coords = rng.normal(0, 1e4, (k, 2))
        if rng.random() < 0.05:
            coords = np.column_stack([coords, rng.normal(0, 10, k)])
        lines.append(LineString(coords))
    edges = gpd.GeoDataFrame(
        {
            "u": u,
            "v": v,
            "key": rng.integers(0, 4, n_edges),
            "length": length,
            "highway": rng.choice(
                np.array(
                    ["residential", "footway|path", None, "", "trunk"], dtype=object
                ),
                n_edges,
            ),
        },
        geometry=lines,
        crs="EPSG:3857",
    )
    return nodes, edges


@pytest.mark.parametrize("seed", range(12))
def test_every_digest_is_the_row_by_row_one(seed: int) -> None:
    nodes, edges = _random_network(seed)

    assert semantic_network_tables_sha256(nodes, edges) == _row_by_row_semantic(
        nodes, edges
    )
    assert legacy_network_sha256(nodes, edges) == _row_by_row_legacy(nodes, edges)


def test_chunking_does_not_change_a_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    nodes, edges = _random_network(3)
    want = (_row_by_row_semantic(nodes, edges), _row_by_row_legacy(nodes, edges))

    for rows in (1, 2, 7, 64):
        monkeypatch.setattr(table_digest, "_CHUNK_ROWS", rows)
        got = (
            semantic_network_tables_sha256(nodes, edges),
            legacy_network_sha256(nodes, edges),
        )
        assert got == want, rows


def test_ids_of_any_type_hash_as_their_str() -> None:
    """The row code hashed ``str(id)``: unsigned, Python-object and text ids too."""
    nodes, edges = _fixture()
    as_text = {k: f"n{k}" for k in nodes["osmid"]}
    variants = [
        (
            nodes.assign(osmid=nodes["osmid"].astype(np.uint64)),
            edges.assign(
                u=edges["u"].astype(np.uint64), v=edges["v"].astype(np.uint64)
            ),
        ),
        (
            nodes.assign(osmid=nodes["osmid"].astype(object)),
            edges.assign(u=edges["u"].astype(object), v=edges["v"].astype(object)),
        ),
        (
            nodes.assign(osmid=nodes["osmid"].map(as_text)),
            edges.assign(u=edges["u"].map(as_text), v=edges["v"].map(as_text)),
        ),
    ]
    for variant_nodes, variant_edges in variants:
        assert semantic_network_tables_sha256(
            variant_nodes, variant_edges
        ) == _row_by_row_semantic(variant_nodes, variant_edges)
        assert legacy_network_sha256(variant_nodes, variant_edges) == (
            _row_by_row_legacy(variant_nodes, variant_edges)
        )


def test_duplicate_ids_and_empty_tables_hash_as_before() -> None:
    nodes, edges = _fixture()
    doubled = pd.concat([nodes, nodes.iloc[[1, 0]]], ignore_index=True)
    for variant_nodes, variant_edges in (
        (doubled, edges),
        (nodes, edges.iloc[0:0]),
        (nodes.iloc[0:0], edges.iloc[0:0]),
    ):
        assert semantic_network_tables_sha256(
            variant_nodes, variant_edges
        ) == _row_by_row_semantic(variant_nodes, variant_edges)
        assert legacy_network_sha256(variant_nodes, variant_edges) == (
            _row_by_row_legacy(variant_nodes, variant_edges)
        )


def test_a_street_count_that_is_not_a_whole_number_is_refused() -> None:
    """``struct.pack("!q", ...)`` refused one; a cast would have hashed it truncated."""
    nodes, edges = _fixture()
    nodes = nodes.assign(street_count=nodes["street_count"].astype(float) + 0.5)

    with pytest.raises((TypeError, ValueError, struct.error)):
        _row_by_row_semantic(nodes, edges)
    with pytest.raises((TypeError, ValueError)):
        semantic_network_tables_sha256(nodes, edges)


def test_the_digest_still_ignores_row_order_and_parallel_edge_keys() -> None:
    nodes, edges = _fixture()
    base = semantic_network_tables_sha256(nodes, edges)
    relabeled = edges.assign(key=edges["key"].to_numpy()[::-1])

    assert semantic_network_tables_sha256(nodes.iloc[::-1], edges.iloc[::-1]) == base
    assert semantic_network_tables_sha256(nodes, relabeled) == base
