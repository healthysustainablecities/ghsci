# ruff: noqa: T201
"""Prototype sample-point path: parity vs production + speed comparison.

python bench/bench_proto_points.py parity 50        # lattice parity
python bench/bench_proto_points.py laspalmas        # real-network parity
python bench/bench_proto_points.py speed 400        # prototype timing, both emits
"""

from __future__ import annotations

import json
import resource
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import shapely

BENCH_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH_DIR))

from bench_baseline import SCRATCH, _sample_point_params  # noqa: E402
from fixtures import (  # noqa: E402
    LAS_PALMAS_NET,
    fishnet_cells_4326,
    graph_bounds_4326,
    grid_result,
    lattice_graph,
    make_ctx,
    network_result,
    region_result,
    write_graph_parquet,
)


def _production(params, ctx, nodes_path, edges_path, target_crs, cells, region):
    from ghsci.loaders.builtins.sample_point import SamplePointLoader

    upstreams = {
        "network": network_result(
            nodes_path, edges_path, target_crs, sha=f"parity-{uuid4()}"
        ),
        "raster_grid": grid_result(cells),
        "region": region_result(region),
        "open_space": SimpleNamespace(applied={"features": []}),
    }
    t0 = time.perf_counter()
    batch = SamplePointLoader().derive(ctx, upstreams)
    return batch, time.perf_counter() - t0


def _proto(params, ctx, nodes_path, edges_path, target_crs, cells, region, emit):
    from proto_points import derive_proto

    timings: dict[str, float] = {}
    t0 = time.perf_counter()
    out = derive_proto(
        ctx,
        params,
        nodes_path=nodes_path,
        edges_path=edges_path,
        target_crs=target_crs,
        cells=cells,
        region_polygon_4326=region,
        emit=emit,
        timings=timings,
    )
    return out, time.perf_counter() - t0, timings


def _point_key(f) -> tuple:
    """Order-independent physical identity of a sample point: its undirected
    edge + its position along it. ``point_index``/``source_record_ref`` are
    walk-order artifacts (production walks node-grouped ``graph.edges()``,
    the prototype walks parquet row order), so parity compares the physical
    point sets, not the counters."""
    a = f.attributes_json
    u, v = a["edge_u"], a["edge_v"]
    lo, hi = (u, v) if str(u) <= str(v) else (v, u)
    # n1/n2 distances are direction-symmetric identifiers of the position.
    d1, d2 = round(a["n1_distance"], 6), round(a["n2_distance"], 6)
    if lo != u:
        d1, d2 = d2, d1
    return (lo, hi, d1, d2)


def _compare(batch, proto_out) -> dict:
    pf = batch.features
    qf, qr = proto_out
    prod = {_point_key(f): f for f in pf}
    prot = {_point_key(f): f for f in qf}
    dup_note = {
        "prod_key_dups": len(pf) - len(prod),
        "proto_key_dups": len(qf) - len(prot),
    }
    only_p = sorted(set(prod) - set(prot))
    only_q = sorted(set(prot) - set(prod))
    n_geom = n_attr = 0
    max_geom_delta = 0.0
    cont_prod = {
        str(r.child_feature_id): str(r.parent_feature_id) for r in batch.relationships
    }
    cont_prot = {str(r.child_feature_id): str(r.parent_feature_id) for r in qr}
    n_cont_diff = 0
    for key, f in prod.items():
        g = prot.get(key)
        if g is None:
            continue
        p1 = shapely.from_wkb(bytes.fromhex(f.geometry_wkb_hex))
        p2 = shapely.from_wkb(bytes.fromhex(g.geometry_wkb_hex))
        d = p1.distance(p2)
        max_geom_delta = max(max_geom_delta, d)
        if d > 1e-6:
            n_geom += 1
        a, b = f.attributes_json, g.attributes_json
        if str(a.get("cell_population")) != str(b.get("cell_population")):
            n_attr += 1
        has_p = str(f.id) in cont_prod
        has_q = str(g.id) in cont_prot
        if has_p != has_q:
            n_cont_diff += 1
    return {
        "n_prod": len(pf),
        "n_proto": len(qf),
        **dup_note,
        "keys_only_production": [str(k) for k in only_p[:3]],
        "keys_only_proto": [str(k) for k in only_q[:3]],
        "n_key_diff": len(only_p) + len(only_q),
        "geom_gt_1um": n_geom,
        "max_geom_delta_m": max_geom_delta,
        "cell_pop_mismatch": n_attr,
        "containment_presence_mismatch": n_cont_diff,
        "n_rel_prod": len(batch.relationships),
        "n_rel_proto": len(qr),
    }


def parity_lattice(n_side: int) -> None:
    g = lattice_graph(n_side)
    nodes_path, edges_path = write_graph_parquet(g, SCRATCH / f"parity_{n_side}")
    cells = fishnet_cells_4326(g)
    region = graph_bounds_4326(g)
    params = _sample_point_params()
    ctx = make_ctx(params, SCRATCH / "parity")
    batch, t_prod = _production(
        params, ctx, nodes_path, edges_path, g.graph["crs"], cells, region
    )
    proto_out, t_proto, timings = _proto(
        params, ctx, nodes_path, edges_path, g.graph["crs"], cells, region, "pydantic"
    )
    print(
        json.dumps(
            {
                "bench": "points_parity",
                "label": f"lattice_{n_side}",
                **_compare(batch, proto_out),
                "t_production_s": round(t_prod, 2),
                "t_proto_s": round(t_proto, 2),
                "speedup": round(t_prod / max(t_proto, 1e-9), 1),
                "proto_timings": {k: round(v, 3) for k, v in timings.items()},
            },
            indent=2,
        )
    )


def parity_laspalmas() -> None:
    import geopandas as gpd

    nodes_path = f"{LAS_PALMAS_NET}/nodes.parquet"
    edges_path = f"{LAS_PALMAS_NET}/edges.parquet"
    nodes = gpd.read_parquet(nodes_path)
    target_crs = str(nodes.crs)

    # rebuild the same fishnet fixtures the baseline used
    import math

    import pyproj
    import shapely.ops

    minx, miny, maxx, maxy = nodes.total_bounds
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
    cells = [
        SimpleNamespace(
            id=uuid4(),
            type_slug="grid_cell",
            source_record_ref=f"px_{int(rrg[k])}_{int(ccg[k])}",
            geometry_wkb_hex=shapely.wkb.dumps(
                shapely.ops.transform(to_4326, geom), hex=True
            ),
            attributes_json={"population_total": 100.0},
        )
        for k, geom in enumerate(boxes)
    ]
    region = shapely.ops.transform(
        to_4326, shapely.geometry.box(minx, miny, maxx, maxy)
    )
    params = _sample_point_params()
    ctx = make_ctx(params, SCRATCH / "parity")
    batch, t_prod = _production(
        params, ctx, nodes_path, edges_path, target_crs, cells, region
    )
    proto_out, t_proto, timings = _proto(
        params, ctx, nodes_path, edges_path, target_crs, cells, region, "pydantic"
    )
    print(
        json.dumps(
            {
                "bench": "points_parity",
                "label": "las_palmas",
                **_compare(batch, proto_out),
                "t_production_s": round(t_prod, 2),
                "t_proto_s": round(t_proto, 2),
                "speedup": round(t_prod / max(t_proto, 1e-9), 1),
                "proto_timings": {k: round(v, 3) for k, v in timings.items()},
            },
            indent=2,
        )
    )


def speed(n_side: int) -> None:
    g = lattice_graph(n_side)
    nodes_path, edges_path = write_graph_parquet(g, SCRATCH / f"speed_{n_side}")
    cells = fishnet_cells_4326(g)
    region = graph_bounds_4326(g)
    params = _sample_point_params()
    ctx = make_ctx(params, SCRATCH / "speed")
    for emit in ("pydantic", "arrow"):
        out, dt, timings = _proto(
            params, ctx, nodes_path, edges_path, g.graph["crs"], cells, region, emit
        )
        n = len(out[0]) if isinstance(out, tuple) else len(out["source_record_ref"])
        print(
            json.dumps(
                {
                    "bench": "points_proto_speed",
                    "emit": emit,
                    "label": f"lattice_{n_side}",
                    "n_points": n,
                    "t_s": round(dt, 2),
                    "us_per_point": round(dt / max(1, n) * 1e6, 1),
                    "proto_timings": {k: round(v, 3) for k, v in timings.items()},
                    "peak_rss_mb": round(
                        resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20, 1
                    ),
                }
            )
        )


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "parity":
        parity_lattice(int(sys.argv[2]) if len(sys.argv) > 2 else 50)
    elif mode == "laspalmas":
        parity_laspalmas()
    elif mode == "speed":
        speed(int(sys.argv[2]) if len(sys.argv) > 2 else 400)
    else:
        raise SystemExit(f"unknown mode {mode!r}")
