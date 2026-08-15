# ruff: noqa: T201
"""Prototype raster path: parity vs production + speed/RSS comparison.

python bench/bench_proto_raster.py parity 5 10     # strict output comparison
python bench/bench_proto_raster.py speed 20 100    # prototype timing (pydantic + arrow emit)
"""

from __future__ import annotations

import json
import resource
import sys
import time
from pathlib import Path
from uuid import UUID, uuid4

BENCH_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH_DIR))

from fixtures import GHS_TILE, TURIN_LAT, TURIN_LON, box_around, make_ctx  # noqa: E402


def _params():
    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams

    return RasterGridLoaderParams(
        source_path=GHS_TILE,
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        nodata_policy="zero",
        validate_as_cog=False,
    )


def _shared(side_km: float):
    params = _params()
    ctx = make_ctx(params.model_dump(mode="json"), BENCH_DIR / "scratch" / "proto")
    region = box_around(TURIN_LON, TURIN_LAT, side_km)
    ft_id = UUID(params.feature_type_id)
    region_id = uuid4()
    return params, ctx, region, ft_id, region_id


def run_production(side_km: float):
    from ghsci.loaders.builtins._raster_grid_core import iterate_pixels_vectorized

    params, ctx, region, ft_id, region_id = _shared(side_km)
    t0 = time.perf_counter()
    out = iterate_pixels_vectorized(
        ctx,
        params,
        region,
        ft_id,
        region_id,
        analysis_region_polygon_4326=region,
        analysis_region_id=region_id,
    )
    return out, time.perf_counter() - t0, ctx, params


def run_proto(side_km: float, emit: str):
    from proto_raster import iterate_pixels_proto

    params, ctx, region, ft_id, region_id = _shared(side_km)
    t0 = time.perf_counter()
    out = iterate_pixels_proto(
        ctx,
        params,
        region,
        ft_id,
        region_id,
        analysis_region_polygon_4326=region,
        analysis_region_id=region_id,
        emit=emit,
    )
    return out, time.perf_counter() - t0


def parity(side_km: float) -> None:
    (pf, po, pr), t_prod, ctx, params = run_production(side_km)
    # Rebuild proto with the SAME ctx/ft ids for id-level comparison.
    from proto_raster import iterate_pixels_proto

    region = box_around(TURIN_LON, TURIN_LAT, side_km)
    ft_id = UUID(params.feature_type_id)
    t0 = time.perf_counter()
    qf, qo, qr = iterate_pixels_proto(
        ctx,
        params,
        region,
        ft_id,
        uuid4(),
        analysis_region_polygon_4326=region,
        analysis_region_id=uuid4(),
        emit="pydantic",
    )
    t_proto = time.perf_counter() - t0

    errs: list[str] = []
    if len(pf) != len(qf):
        errs.append(f"feature count {len(pf)} vs {len(qf)}")
    prod_by_ref = {f.source_record_ref: f for f in pf}
    proto_by_ref = {f.source_record_ref: f for f in qf}
    if set(prod_by_ref) != set(proto_by_ref):
        only_p = list(set(prod_by_ref) - set(proto_by_ref))[:5]
        only_q = list(set(proto_by_ref) - set(prod_by_ref))[:5]
        errs.append(f"ref sets differ; prod-only {only_p} proto-only {only_q}")
    n_geom_diff = n_val_diff = n_frac_diff = n_area_diff = 0
    max_frac_delta = max_area_delta = 0.0
    for ref, f in prod_by_ref.items():
        g = proto_by_ref.get(ref)
        if g is None:
            continue
        if f.geometry_wkb_hex.upper() != g.geometry_wkb_hex.upper():
            n_geom_diff += 1
        a, b = f.attributes_json, g.attributes_json
        if a["population_total"] != b["population_total"]:
            n_val_diff += 1
        d = abs(
            a["analysis_region_overlap_fraction"]
            - b["analysis_region_overlap_fraction"]
        )
        max_frac_delta = max(max_frac_delta, d)
        if d > 1e-9:
            n_frac_diff += 1
        d = abs(a["area_km2"] - b["area_km2"]) / max(a["area_km2"], 1e-12)
        max_area_delta = max(max_area_delta, d)
        if d > 1e-9:
            n_area_diff += 1
    if len(pr) != len(qr):
        errs.append(f"relationship count {len(pr)} vs {len(qr)}")
    if len(po) != len(qo):
        errs.append(f"observation count {len(po)} vs {len(qo)}")
    print(
        json.dumps(
            {
                "bench": "raster_parity",
                "side_km": side_km,
                "n_cells": len(pf),
                "errors": errs,
                "geom_mismatch": n_geom_diff,
                "value_mismatch": n_val_diff,
                "frac_mismatch_gt_1e-9": n_frac_diff,
                "max_frac_delta": max_frac_delta,
                "area_rel_mismatch_gt_1e-9": n_area_diff,
                "max_area_rel_delta": max_area_delta,
                "t_production_s": round(t_prod, 2),
                "t_proto_s": round(t_proto, 2),
                "speedup": round(t_prod / max(t_proto, 1e-9), 1),
            },
            indent=2,
        )
    )


def speed(side_km: float) -> None:
    for emit in ("pydantic", "arrow"):
        out, dt = run_proto(side_km, emit)
        n = len(out[0]) if isinstance(out, tuple) else len(out["record_ref"])
        print(
            json.dumps(
                {
                    "bench": "raster_proto_speed",
                    "emit": emit,
                    "side_km": side_km,
                    "n_cells": n,
                    "t_s": round(dt, 2),
                    "us_per_cell": round(dt / max(1, n) * 1e6, 1),
                    "peak_rss_mb": round(
                        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20, 1
                    ),
                }
            )
        )


if __name__ == "__main__":
    mode = sys.argv[1]
    sizes = [float(a) for a in sys.argv[2:]] or [5]
    for s in sizes:
        parity(s) if mode == "parity" else speed(s)
