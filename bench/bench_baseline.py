# ruff: noqa: T201
"""Baseline scaling benchmark for the two metro-scale hot loaders.

Measures the REAL current code (ghsci.loaders.builtins.*) on:

  raster   — RasterGridLoader's pixel path (iterate_pixels_vectorized) over the
             cached GHS-POP Europe tile, square regions of growing side length
             centred on Turin, up to Greater-Melbourne area (100x100 km).
  points   — SamplePointLoader.derive on synthetic reciprocal street lattices
             of growing size (real parquet→osmnx rebuild path included, timed
             separately via the loader's own lru key), plus the real Las
             Palmas network artifact as an anchor.

Usage (venv python, worktree src on PYTHONPATH):
  python bench/bench_baseline.py raster 5 10 20
  python bench/bench_baseline.py points 50 100 200
  python bench/bench_baseline.py laspalmas

Results append to bench/results/baseline.jsonl (one JSON object per run).
"""

from __future__ import annotations

import json
import resource
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

BENCH_DIR = Path(__file__).resolve().parent
RESULTS = BENCH_DIR / "results" / "baseline.jsonl"
SCRATCH = BENCH_DIR / "scratch"

sys.path.insert(0, str(BENCH_DIR))

from fixtures import (  # noqa: E402
    GHS_TILE,
    LAS_PALMAS_NET,
    TURIN_LAT,
    TURIN_LON,
    box_around,
    fishnet_cells_4326,
    graph_bounds_4326,
    grid_result,
    lattice_graph,
    make_ctx,
    network_result,
    region_result,
    write_graph_parquet,
)


def record(row: dict) -> None:
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    row["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    with RESULTS.open("a") as f:
        f.write(json.dumps(row) + "\n")
    print(json.dumps(row, indent=2))


def peak_rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)


# ------------------------------------------------------------------ raster


def bench_raster(side_km: float) -> None:
    from ghsci.loaders.builtins._raster_grid_core import iterate_pixels_vectorized
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams

    params = RasterGridLoaderParams(
        source_path=GHS_TILE,
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        nodata_policy="zero",
        validate_as_cog=False,
    )
    ctx = make_ctx(params.model_dump(mode="json"), SCRATCH / "raster")
    region = box_around(TURIN_LON, TURIN_LAT, side_km)

    t0 = time.perf_counter()
    cells, observations, relationships = iterate_pixels_vectorized(
        ctx,
        params,
        region,
        feature_type_id=uuid4(),
        region_id=uuid4(),
        analysis_region_polygon_4326=region,
        analysis_region_id=uuid4(),
    )
    dt = time.perf_counter() - t0
    record(
        {
            "bench": "raster_baseline",
            "side_km": side_km,
            "n_cells": len(cells),
            "n_obs": len(observations),
            "n_rel": len(relationships),
            "derive_s": round(dt, 3),
            "us_per_cell": round(dt / max(1, len(cells)) * 1e6, 1),
            "peak_rss_mb": round(peak_rss_mb(), 1),
        }
    )
    return cells


# ------------------------------------------------------------------ points


def _sample_point_params(analysis_region: bool = True) -> dict:
    """Production-resolver param mirror (apply_resolution.py + SamplePointsConfig
    defaults): 30 m interval, 4326 grid storage, analysis-region origin clip."""
    p = {
        "feature_type_id": str(uuid4()),
        "grid_crs": "EPSG:4326",
        "region_record_ref": "project_region",
        "origin_model": "street_sample_points",
        "interval_m": 30.0,
        "clip_to_grid_cells": False,
        "dedup_coincident": False,
        "exclude_open_space": False,
        "origin_pop_threshold": {
            "enabled": True,
            "value": 1.0,
            "on_missing": "drop",
        },
    }
    if analysis_region:
        p["analysis_region_record_ref"] = "project_region"
    return p


def _run_sample_points(
    label: str,
    nodes_path: str,
    edges_path: str,
    target_crs: str,
    cells: list,
    region_polygon_4326,
    n_nodes: int,
    n_edges_directed: int,
) -> None:
    from ghsci.loaders.builtins.sample_point import SamplePointLoader
    from ghsci.spatial.network_io import _build_graph_cached

    params = _sample_point_params()
    ctx = make_ctx(params, SCRATCH / "points")

    # Cold rebuild, timed on its own: unique sha → guaranteed cache miss.
    cold_sha = f"cold-{uuid4()}"
    t0 = time.perf_counter()
    _build_graph_cached(nodes_path, edges_path, target_crs, cold_sha)
    rebuild_s = time.perf_counter() - t0

    upstreams = {
        "network": network_result(nodes_path, edges_path, target_crs, sha=cold_sha),
        "raster_grid": grid_result(cells),
        "region": region_result(region_polygon_4326),
        "open_space": SimpleNamespace(applied={"features": []}),
    }

    t0 = time.perf_counter()
    batch = SamplePointLoader().derive(ctx, upstreams)
    derive_s = time.perf_counter() - t0

    n_pts = len(batch.features)
    record(
        {
            "bench": "points_baseline",
            "label": label,
            "n_nodes": n_nodes,
            "n_edges_directed": n_edges_directed,
            "n_cells": len(cells),
            "n_points": n_pts,
            "n_rel": len(batch.relationships),
            "graph_rebuild_s": round(rebuild_s, 3),
            "derive_warmgraph_s": round(derive_s, 3),
            "us_per_point": round(derive_s / max(1, n_pts) * 1e6, 1),
            "peak_rss_mb": round(peak_rss_mb(), 1),
        }
    )


def bench_points_synthetic(n_side: int) -> None:
    g = lattice_graph(n_side)
    out = SCRATCH / f"lattice_{n_side}"
    nodes_path, edges_path = write_graph_parquet(g, out)
    t0 = time.perf_counter()
    cells = fishnet_cells_4326(g)
    fixtures_s = time.perf_counter() - t0
    region = graph_bounds_4326(g)
    print(
        f"[lattice {n_side}] fixtures: {len(cells)} cells in {fixtures_s:.1f}s",
        flush=True,
    )
    _run_sample_points(
        f"lattice_{n_side}",
        nodes_path,
        edges_path,
        g.graph["crs"],
        cells,
        region,
        g.number_of_nodes(),
        g.number_of_edges(),
    )


def bench_las_palmas() -> None:
    import geopandas as gpd

    nodes_path = f"{LAS_PALMAS_NET}/nodes.parquet"
    edges_path = f"{LAS_PALMAS_NET}/edges.parquet"
    nodes = gpd.read_parquet(nodes_path)
    target_crs = str(nodes.crs)
    n_nodes = len(nodes)
    import pyarrow.parquet as pq

    edges_n = pq.read_metadata(edges_path).num_rows

    # Fishnet stand-in for the (uncached) Las Palmas population grid: same
    # storage contract (4326 WKB), same containment work.
    minx, miny, maxx, maxy = nodes.total_bounds
    import math

    import numpy as np
    import pyproj
    import shapely
    import shapely.ops

    cell_m = 100.0
    to_4326 = pyproj.Transformer.from_crs(
        target_crs, "EPSG:4326", always_xy=True
    ).transform
    cols = np.arange(max(1, math.ceil((maxx - minx) / cell_m)))
    rows = np.arange(max(1, math.ceil((maxy - miny) / cell_m)))
    ccg, rrg = np.meshgrid(cols, rows)
    ccg, rrg = ccg.ravel(), rrg.ravel()
    x1 = minx + ccg * cell_m
    y1 = miny + rrg * cell_m
    boxes = shapely.box(x1, y1, x1 + cell_m, y1 + cell_m)
    cells = []
    for k, geom in enumerate(boxes):
        cells.append(
            SimpleNamespace(
                id=uuid4(),
                type_slug="grid_cell",
                source_record_ref=f"px_{int(rrg[k])}_{int(ccg[k])}",
                geometry_wkb_hex=shapely.wkb.dumps(
                    shapely.ops.transform(to_4326, geom), hex=True
                ),
                attributes_json={"population_total": 100.0},
            )
        )
    region = shapely.ops.transform(
        to_4326, shapely.geometry.box(minx, miny, maxx, maxy)
    )
    _run_sample_points(
        "las_palmas_real_net",
        nodes_path,
        edges_path,
        target_crs,
        cells,
        region,
        n_nodes,
        edges_n,
    )


# ------------------------------------------------------------------ main

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "raster"
    args = [float(a) for a in sys.argv[2:]] if len(sys.argv) > 2 else []
    if mode == "raster":
        for side in args or [5, 10, 20]:
            bench_raster(side)
    elif mode == "points":
        for n in args or [50, 100]:
            bench_points_synthetic(int(n))
    elif mode == "laspalmas":
        bench_las_palmas()
    else:
        raise SystemExit(f"unknown mode {mode!r}")
