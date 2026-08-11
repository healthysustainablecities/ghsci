# ruff: noqa: T201
"""Raster-native population: value parity vs the materialized vector grid,
plus Melbourne-scale timings.

  python bench/bench_proto_native.py parity 20     # values vs production cells
  python bench/bench_proto_native.py speed 100     # A: 2.5M point sample, B: zonal
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

BENCH_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH_DIR))

from bench_proto_raster import run_production  # noqa: E402
from fixtures import GHS_TILE, TURIN_LAT, TURIN_LON, box_around  # noqa: E402
from proto_raster_native import (  # noqa: E402
    regional_population,
    sample_population_at_points,
)


def parity(side_km: float) -> None:
    import rasterio

    (cells, _obs, _rel), t_prod, _ctx, _params = run_production(side_km)
    region = box_around(TURIN_LON, TURIN_LAT, side_km)

    # --- B: regional totals ---
    total_vector = 0.0
    by_rowcol: dict[tuple[int, int], float] = {}
    for f in cells:
        a = f.attributes_json
        pop = a["population_total"]
        total_vector += pop * a["analysis_region_overlap_fraction"]
        by_rowcol[(a["row"], a["col"])] = pop

    total_raster, stats, t_zonal = regional_population(GHS_TILE, region)
    rel_delta = abs(total_raster - total_vector) / max(total_vector, 1e-9)

    # --- A: point sampling vs containing-cell stamp ---
    rng = np.random.default_rng(42)
    minx, miny, maxx, maxy = region.bounds
    n_pts = 200_000
    xs = rng.uniform(minx, maxx, n_pts)
    ys = rng.uniform(miny, maxy, n_pts)
    pts = np.column_stack([xs, ys])
    sampled, t_sample = sample_population_at_points(GHS_TILE, pts)

    with rasterio.open(GHS_TILE) as src:
        inv = ~src.transform
        cols, rows = inv * (xs, ys)
        rows = np.floor(rows).astype(np.int64)
        cols = np.floor(cols).astype(np.int64)
    n_checked = n_mismatch = n_outside_grid = 0
    max_delta = 0.0
    for i in range(n_pts):
        cell_pop = by_rowcol.get((int(rows[i]), int(cols[i])))
        if cell_pop is None:
            n_outside_grid += 1
            continue
        v = sampled[i]
        v = 0.0 if np.isnan(v) else v  # nodata_policy="zero" equivalence
        n_checked += 1
        d = abs(v - cell_pop)
        max_delta = max(max_delta, d)
        if d > 1e-9:
            n_mismatch += 1

    print(
        json.dumps(
            {
                "bench": "native_parity",
                "side_km": side_km,
                "n_cells_vector": len(cells),
                "total_vector": round(total_vector, 3),
                "total_raster": round(total_raster, 3),
                "rel_delta": rel_delta,
                "zonal_s": round(t_zonal, 2),
                "boundary_px": int(stats["n_boundary_px"]),
                "points_checked": n_checked,
                "points_outside_grid": n_outside_grid,
                "point_value_mismatch": n_mismatch,
                "point_max_delta": max_delta,
                "point_sample_s_200k": round(t_sample, 2),
                "t_production_grid_s": round(t_prod, 2),
            },
            indent=2,
        )
    )


def speed(side_km: float) -> None:
    region = box_around(TURIN_LON, TURIN_LAT, side_km)
    rng = np.random.default_rng(7)
    minx, miny, maxx, maxy = region.bounds
    n = 2_500_000
    pts = np.column_stack([rng.uniform(minx, maxx, n), rng.uniform(miny, maxy, n)])
    _sampled, t_sample = sample_population_at_points(GHS_TILE, pts)
    total, stats, t_zonal = regional_population(GHS_TILE, region)
    print(
        json.dumps(
            {
                "bench": "native_speed",
                "side_km": side_km,
                "point_sample_s_2._5M": round(t_sample, 2),
                "zonal_s": round(t_zonal, 2),
                "zonal_total": round(total, 1),
                "boundary_px": int(stats["n_boundary_px"]),
            }
        )
    )


if __name__ == "__main__":
    mode = sys.argv[1]
    side = float(sys.argv[2]) if len(sys.argv) > 2 else 20.0
    parity(side) if mode == "parity" else speed(side)
