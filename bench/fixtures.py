"""Benchmark fixtures — fabricate the minimal inputs the two hot loaders need.

Everything here is bench-only scaffolding: SimpleNamespace stand-ins for
LoaderRunResult/FeatureWrite where the loader only duck-reads attributes.
The loader code under measurement is the REAL code from ghsci.*.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import networkx as nx
import numpy as np
import pyproj
import shapely
import shapely.geometry
import shapely.ops

from ghsci.loaders.types import LoaderContext

TURIN_LON, TURIN_LAT = 7.65, 45.05

# GHS-POP Europe tile cached by the Turin run (EPSG:4326, 3 arcsec, 0-10E/39-49N).
GHS_TILE = (
    "/Users/rschifan/Desktop/projects/ghsci/data/cache/population/_src/"
    "ghsl_E2025_R5_C19.tif"
)

LAS_PALMAS_NET = (
    "/Users/rschifan/Desktop/projects/ghsci/data/artifacts/"
    "9c92613a-1703-4d35-aee8-a8b360d5056f/network/graph/"
    "951e46d0872ad2934c056792e10ab9dd927f862157e59ed713c3168d5d93307a/"
    "67dc4015-54da-4feb-a819-14f6925a9931"
)


def make_ctx(params: dict[str, Any], scratch: Path) -> LoaderContext:
    scratch.mkdir(parents=True, exist_ok=True)
    return LoaderContext(
        project_id=uuid4(),
        source_id=uuid4(),
        ingestion_run_id=uuid4(),
        config_snapshot_id=uuid4(),
        raw_dir=scratch / "raw",
        standardized_dir=scratch / "std",
        work_dir=scratch / "work",
        params=params,
        started_at=datetime.now(UTC),
    )


def box_around(lon: float, lat: float, side_km: float) -> shapely.geometry.Polygon:
    """EPSG:4326 square of side_km centred on (lon, lat)."""
    dlat = side_km / 111.32 / 2
    dlon = side_km / (111.32 * math.cos(math.radians(lat))) / 2
    return shapely.geometry.box(lon - dlon, lat - dlat, lon + dlon, lat + dlat)


# ---------------------------------------------------------------- network fixtures


def lattice_graph(
    n_side: int, spacing_m: float = 100.0, crs: str = "EPSG:32632"
) -> nx.MultiDiGraph:
    """Synthetic street lattice: n_side x n_side nodes, edges both directions
    (reciprocal, like an osmnx pedestrian MultiDiGraph). Origin near Turin's
    UTM 32N coordinates so reprojection to 4326 lands on real ground."""
    x0, y0 = 350_000.0, 4_990_000.0
    g = nx.MultiDiGraph()
    g.graph["crs"] = crs
    for i in range(n_side):
        for j in range(n_side):
            g.add_node(i * n_side + j, x=x0 + j * spacing_m, y=y0 + i * spacing_m)
    for i in range(n_side):
        for j in range(n_side):
            u = i * n_side + j
            if j + 1 < n_side:
                v = u + 1
                g.add_edge(u, v, 0, length=spacing_m)
                g.add_edge(v, u, 0, length=spacing_m)
            if i + 1 < n_side:
                v = u + n_side
                g.add_edge(u, v, 0, length=spacing_m)
                g.add_edge(v, u, 0, length=spacing_m)
    return g


def graph_bounds_4326(g: nx.MultiDiGraph) -> shapely.geometry.Polygon:
    xs = [d["x"] for _, d in g.nodes(data=True)]
    ys = [d["y"] for _, d in g.nodes(data=True)]
    box = shapely.geometry.box(min(xs), min(ys), max(xs), max(ys))
    to_4326 = pyproj.Transformer.from_crs(
        g.graph["crs"], "EPSG:4326", always_xy=True
    ).transform
    return shapely.ops.transform(to_4326, box)


def fishnet_cells_4326(
    g: nx.MultiDiGraph, cell_m: float = 100.0, pop: float = 100.0
) -> list[SimpleNamespace]:
    """grid_cell fixtures over the graph's bbox: built in the graph's metric CRS,
    stored as EPSG:4326 WKB hex — exactly RasterGridLoader's storage contract,
    so SamplePointLoader pays its real per-cell reproject on the way back."""
    xs = [d["x"] for _, d in g.nodes(data=True)]
    ys = [d["y"] for _, d in g.nodes(data=True)]
    minx, miny, maxx, maxy = min(xs), min(ys), max(xs), max(ys)
    nx_cells = max(1, math.ceil((maxx - minx) / cell_m))
    ny_cells = max(1, math.ceil((maxy - miny) / cell_m))
    to_4326 = pyproj.Transformer.from_crs(
        g.graph["crs"], "EPSG:4326", always_xy=True
    ).transform

    # Vectorized construction of the fixture set (fixture cost, not measured).
    cols = np.arange(nx_cells)
    rows = np.arange(ny_cells)
    cc, rr = np.meshgrid(cols, rows)
    cc, rr = cc.ravel(), rr.ravel()
    x1 = minx + cc * cell_m
    y1 = miny + rr * cell_m
    boxes = shapely.box(x1, y1, x1 + cell_m, y1 + cell_m)

    cells: list[SimpleNamespace] = []
    for k, geom in enumerate(boxes):
        geom4326 = shapely.ops.transform(to_4326, geom)
        cells.append(
            SimpleNamespace(
                id=uuid4(),
                type_slug="grid_cell",
                source_record_ref=f"px_{int(rr[k])}_{int(cc[k])}",
                geometry_wkb_hex=shapely.wkb.dumps(geom4326, hex=True),
                attributes_json={"population_total": pop},
            )
        )
    return cells


def cells_from_features(features: list[Any]) -> list[SimpleNamespace]:
    """Adapt RasterGridLoader FeatureWrite output into sample-point upstream
    fixtures (drops pydantic weight; keeps the read attributes)."""
    return [
        SimpleNamespace(
            id=f.id,
            type_slug=f.type_slug,
            source_record_ref=f.source_record_ref,
            geometry_wkb_hex=f.geometry_wkb_hex,
            attributes_json=f.attributes_json,
        )
        for f in features
    ]


def network_result(
    nodes_path: str, edges_path: str, target_crs: str, sha: str = "bench"
) -> SimpleNamespace:
    """``sha`` keys the loader's graph lru-cache: a fresh value forces a cold
    ``graph_from_gdfs`` rebuild, a repeated value hits the warm cache — the
    bench uses that to split rebuild cost from walk+emit cost."""
    sentinel = SimpleNamespace(
        type_slug="network",
        attributes_json={
            "nodes_path": nodes_path,
            "edges_path": edges_path,
            "target_crs": target_crs,
            "artifact_sha256": sha,
        },
    )
    return SimpleNamespace(applied={"features": [sentinel]})


def write_graph_parquet(g: nx.MultiDiGraph, out_dir: Path) -> tuple[str, str]:
    """Persist a synthetic graph as osmnx-convention GeoParquet nodes+edges —
    the same artifact shape NetworkLoader writes — so SamplePointLoader's real
    parquet→graph rebuild path runs against it."""
    import osmnx as ox

    out_dir.mkdir(parents=True, exist_ok=True)
    nodes_gdf, edges_gdf = ox.graph_to_gdfs(g)
    nodes_path = out_dir / "nodes.parquet"
    edges_path = out_dir / "edges.parquet"
    nodes_gdf.reset_index().to_parquet(nodes_path, index=False)
    edges_gdf.reset_index().to_parquet(edges_path, index=False)
    return str(nodes_path), str(edges_path)


def region_result(polygon_4326: shapely.geometry.base.BaseGeometry) -> SimpleNamespace:
    feat = SimpleNamespace(
        type_slug="region",
        source_record_ref="project_region",
        geometry_wkb_hex=shapely.wkb.dumps(polygon_4326, hex=True),
    )
    return SimpleNamespace(applied={"features": [feat]})


def grid_result(cells: list[Any]) -> SimpleNamespace:
    return SimpleNamespace(applied={"features": list(cells)})
