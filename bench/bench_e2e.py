# ruff: noqa: T201
"""End-to-end (derive + real DuckDB persist) measurement of the two hot
loaders on the current branch.

  python bench/bench_e2e.py columnar 100   # current path, Melbourne scale
  python bench/bench_e2e.py legacy 40      # GHSCI_LEGACY_EMIT=1 row path
  python bench/bench_e2e.py columnar 40    # same scale, for the ratio

Chain per run: RasterGridLoader derive+apply over the cached GHS-POP tile
(square region centred on Turin), then SamplePointLoader derive+apply on a
synthetic street lattice whose containment grid is the JUST-PERSISTED raster
cells (applied rows feed the upstream exactly as the runner does). Fresh
DuckDB project backend per run; wall time per stage + peak RSS reported.
"""

from __future__ import annotations

import json
import os
import resource
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

BENCH_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH_DIR))
sys.path.insert(0, str(BENCH_DIR.parent))

from fixtures import (  # noqa: E402
    GHS_TILE,
    TURIN_LAT,
    TURIN_LON,
    box_around,
    lattice_graph,
    make_ctx,
    network_result,
    write_graph_parquet,
)


def rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20


def main(mode: str, side_km: float, n_side: int) -> None:
    assert mode in ("columnar", "legacy")
    if mode == "legacy":
        os.environ["GHSCI_LEGACY_EMIT"] = "1"

    from ghsci.loaders.builtins.raster_grid import (
        RasterGridLoader,
        RasterGridLoaderParams,
    )
    from ghsci.loaders.builtins.sample_point import (
        SamplePointLoader,
        SamplePointLoaderParams,
    )
    from ghsci.storage.ids import ProjectId
    from tests._support.duckdb_backend import duckdb_backend

    out: dict[str, object] = {"bench": "e2e", "mode": mode, "side_km": side_km}
    root = BENCH_DIR / "scratch" / f"e2e_{mode}_{int(side_km)}"
    import shutil

    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)

    with duckdb_backend(root) as b:
        backend = b.open_project_backend(ProjectId(uuid4()))

        # ---- seed feature types + sources (contract-test pattern) ----
        from datetime import UTC, datetime

        from ghsci.storage.interfaces.feature import FeatureWrite

        def seed(slug: str, family: str, slot: str):
            ftype = backend.feature_type.upsert_feature_type(
                type_slug=slug, name=slug, geometry_family=family
            )
            source = backend.source_catalog.register_or_get_source(
                slot_name=slot,
                provider="derived",
                storage_type="vector",
                integration_role="custom",
                loader="bench",
                upstream_version="v1",
                preset_id=None,
                citation={
                    "title": "Synthetic",
                    "attribution": "Synthetic",
                    "license": "CC0-1.0",
                    "citations": ["bench"],
                },
            )
            return ftype, source

        region_t, region_src = seed("region", "polygon", "region")
        grid_t, grid_src = seed("grid_cell", "polygon", "raster_grid")
        sp_t, sp_src = seed("sample_point", "point", "sample_points")

        region_poly = box_around(TURIN_LON, TURIN_LAT, side_km)
        import shapely.wkb as swkb

        region_run = uuid4()
        region_rows = backend.apply_curated_write_batch(
            __import__(
                "ghsci.loaders.types", fromlist=["CuratedWriteBatch"]
            ).CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        id=None,
                        feature_type_id=region_t.id,
                        type_slug="region",
                        source_id=region_src.id,
                        ingestion_run_id=region_run,
                        geometry_wkb_hex=swkb.dumps(region_poly, hex=True),
                        name="bench region",
                        source_record_ref="project_region",
                        attributes_json={},
                        valid_from=datetime.now(UTC),
                    )
                ]
            )
        )["features"]
        region_upstream = SimpleNamespace(applied={"features": region_rows})

        # ---- raster grid: derive + persist ----
        params = RasterGridLoaderParams(
            source_path=GHS_TILE,
            feature_type_id=str(grid_t.id),
            attribute_key="population_total",
            unit="people",
            nodata_policy="zero",
            validate_as_cog=False,
        )
        ctx = make_ctx(params.model_dump(mode="json"), root / "scratch")
        ctx = ctx.model_copy(update={"source_id": grid_src.id})
        loader = RasterGridLoader()

        t0 = time.perf_counter()
        batch = loader.derive_columnar(ctx, {"region": region_upstream})
        t1 = time.perf_counter()
        applied_grid = backend.apply_curated_write_batch(batch)
        t2 = time.perf_counter()
        warm_grid_started = time.perf_counter()
        backend.apply_curated_write_batch(batch)
        warm_grid_s = time.perf_counter() - warm_grid_started
        n_cells = batch.n_features
        out.update(
            {
                "grid_cells": n_cells,
                "grid_derive_s": round(t1 - t0, 2),
                "grid_persist_s": round(t2 - t1, 2),
                "grid_reapply_s": round(warm_grid_s, 2),
            }
        )
        print(json.dumps(out), flush=True)

        # ---- sample points on a lattice contained by those cells ----
        g = lattice_graph(n_side, x0=394_000.0)
        nodes_path, edges_path = write_graph_parquet(g, root / "net")
        sp_params = SamplePointLoaderParams(
            feature_type_id=str(sp_t.id),
            grid_crs="EPSG:4326",
            interval_m=30.0,
        )
        sp_ctx = make_ctx(sp_params.model_dump(mode="json"), root / "scratch")
        sp_ctx = sp_ctx.model_copy(update={"source_id": sp_src.id})
        upstreams = {
            "network": network_result(
                nodes_path, edges_path, g.graph["crs"], sha=f"e2e-{uuid4()}"
            ),
            "raster_grid": SimpleNamespace(
                applied={"features": applied_grid["features"]}
            ),
            "region": region_upstream,
            "open_space": SimpleNamespace(applied={"features": []}),
        }
        sp_loader = SamplePointLoader()
        t3 = time.perf_counter()
        sp_batch = sp_loader.derive_columnar(sp_ctx, upstreams)
        t4 = time.perf_counter()
        backend.apply_curated_write_batch(sp_batch)
        t5 = time.perf_counter()
        warm_sp_started = time.perf_counter()
        backend.apply_curated_write_batch(sp_batch)
        warm_sp_s = time.perf_counter() - warm_sp_started
        out.update(
            {
                # Terminal metro batches intentionally reconstruct no applied
                # Python rows; the columnar batch carries the authoritative
                # produced counts.
                "points": sp_batch.n_features,
                "rels": sp_batch.n_relationships,
                "points_derive_s": round(t4 - t3, 2),
                "points_persist_s": round(t5 - t4, 2),
                "points_reapply_s": round(warm_sp_s, 2),
                "total_s": round((t2 - t0) + (t5 - t3), 2),
                "peak_rss_mb": round(rss_mb(), 1),
            }
        )
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    mode = sys.argv[1]
    side = float(sys.argv[2])
    n_side = int(sys.argv[3]) if len(sys.argv) > 3 else 400
    main(mode, side, n_side)
