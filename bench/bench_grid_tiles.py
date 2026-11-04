# ruff: noqa: T201
"""What a dynamic grid tile costs, with and without the stored block pyramid.

Three questions on a synthetic grid of N 100 m cells (default 250,000, the
grid loader's ceiling), with population on most cells and a region holding
about 70% of them:

  build      — how long storing the block pyramid takes (once per grid change).
  overview   — an overview tile (z < 12), blocks built per request versus read
               from the pyramid.
  indicator  — a tile carrying a population-weighted indicator, first read of
               every tile (a server cache miss), at every zoom.

The indicator tiles are held to the server tile budget of
``docs/architecture/26_FRONTEND_PERFORMANCE.md``: p95 of first reads at most
150 ms at native zooms and 300 ms at overview zooms. The exit status is
non-zero when a leg misses it.

Both engines: the DuckDB leg runs in a temp directory; the Postgres leg needs
a live PostGIS (``GHSCI_TEST_POSTGRES_DSN``) and is skipped without it.

Usage (venv python; BENCH_ENGINES=postgres runs one leg):
  python bench/bench_grid_tiles.py 250000
  GHSCI_TEST_POSTGRES_DSN=postgresql://postgres@127.0.0.1:55432/bench \\
      python bench/bench_grid_tiles.py 250000

Results append to bench/results/grid_tiles.jsonl (one JSON object per run).
"""

from __future__ import annotations

import json
import math
import os
import statistics
import struct
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
RESULTS = BENCH_DIR / "results" / "grid_tiles.jsonl"
sys.path.insert(0, str(BENCH_DIR.parent / "src"))
sys.path.insert(0, str(BENCH_DIR.parent))

from ghsci.spatial.grid_pyramid import (  # noqa: E402
    current_grid_pyramid,
    ensure_grid_pyramid,
)
from ghsci.spatial.pmtiles import PYRAMID_NATIVE_Z  # noqa: E402
from ghsci.storage.ids import IndicatorResultSetId  # noqa: E402
from ghsci.storage.interfaces.feature import FeatureWrite, TileIndicator  # noqa: E402
from ghsci.storage.interfaces.observation import ObservationWrite  # noqa: E402
from tests._support.backends import (  # noqa: E402
    ingestion_run,
    open_backend,
    open_project,
)
from tests._support.relationship_fixtures import containment  # noqa: E402
from tests.integration.test_layers_api import _seed_indicator  # noqa: E402

#: The server tile budget, p95 of first reads (26_FRONTEND_PERFORMANCE.md).
NATIVE_BUDGET_MS = 150.0
OVERVIEW_BUDGET_MS = 300.0
LON0, LAT0 = 12.25, 41.75  # Rome
TILES_PER_ZOOM = 40


def _cell(lon: float, lat: float, dlon: float, dlat: float) -> str:
    ring = [
        (lon, lat),
        (lon + dlon, lat),
        (lon + dlon, lat + dlat),
        (lon, lat + dlat),
        (lon, lat),
    ]
    payload = struct.pack("<BII", 1, 3, 1) + struct.pack("<I", len(ring))
    for x, y in ring:
        payload += struct.pack("<dd", x, y)
    return payload.hex()


def _seed(handle: Any, side: int, dlon: float, dlat: float) -> None:
    source = handle.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version="v1",
        preset_id=None,
        citation={"title": "t", "attribution": "a", "license": "l", "citations": ["x"]},
    )
    grid = handle.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid cell", geometry_family="polygon"
    )
    region_type = handle.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    run = ingestion_run(handle)
    now = datetime.now(UTC)
    cells = handle.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=grid.id,
                type_slug="grid_cell",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_cell(LON0 + j * dlon, LAT0 + i * dlat, dlon, dlat),
                source_record_ref=f"c-{i}-{j}",
                valid_from=now,
            )
            for i in range(side)
            for j in range(side)
        ]
    )
    handle.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=c.id,
                source_id=source.id,
                ingestion_run_id=run,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=float(k % 97),
                unit="persons",
                valid_from=now,
            )
            for k, c in enumerate(cells)
            if k % 11
        ]
    )
    [region] = handle.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_type.id,
                type_slug="region",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_cell(LON0, LAT0, dlon * side, dlat * side),
                source_record_ref="project_region",
                valid_from=now,
            )
        ]
    )
    middle = side / 2
    handle.feature_relationship.bulk_upsert_current_relationships(
        [
            containment(region.id, c.id, run_id=run)
            for k, c in enumerate(cells)
            if (k // side - middle) ** 2 + (k % side - middle) ** 2 < (0.47 * side) ** 2
        ]
    )


def _tiles(z: int, side: int, dlon: float, dlat: float) -> list[tuple[int, int]]:
    n = 1 << z

    def tile(lon: float, lat: float) -> tuple[int, int]:
        r = math.radians(lat)
        return (
            int((lon + 180) / 360 * n),
            int((1 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2 * n),
        )

    x0, y1 = tile(LON0, LAT0)
    x1, y0 = tile(LON0 + side * dlon, LAT0 + side * dlat)
    every = [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    return every[:: max(1, math.ceil(len(every) / TILES_PER_ZOOM))]


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]


def _leg(kind: str, n: int) -> dict[str, Any]:
    side = int(math.sqrt(n))
    dlat = 100 / 111_320
    dlon = 100 / (111_320 * math.cos(math.radians(LAT0 + side * dlat / 2)))
    with (
        tempfile.TemporaryDirectory() as home,
        open_backend(kind, Path(home) / "store") as backend,
    ):
        handle = open_project(backend).backend
        _seed(handle, side, dlon, dlat)
        rsid = _seed_indicator(handle, slug="walkability", grain="grid_cell", value=1.0)
        connections = getattr(backend, "_connections", None)
        if connections is not None:
            # As every loader apply leaves them; without, the scope read plans
            # against empty tables and goes quadratic.
            connections.analyze(("feature", "observation", "feature_relationship"))
            connections.analyze(("indicator_result",))
        t0 = time.perf_counter()
        built = ensure_grid_pyramid(handle)
        build_s = time.perf_counter() - t0
        key = current_grid_pyramid(handle)
        assert built is not None and key is not None
        indicator = TileIndicator(IndicatorResultSetId(rsid), "walkability", "weighted")

        # One pass per variant, so the per-request blocks (seconds each at
        # overview zooms) do not evict the pages the other two read: with a
        # pyramid stored, production never runs them side by side.
        variants: tuple[tuple[str, dict[str, Any]], ...] = (
            ("blocks", {}),
            ("pyramid", {"pyramid_key": key}),
            ("indicator", {"pyramid_key": key, "indicator": indicator}),
        )
        timings: dict[int, dict[str, list[float]]] = {}
        for label, kwargs in variants:
            for z in range(4, PYRAMID_NATIVE_Z + 3):
                if label != "indicator" and z >= PYRAMID_NATIVE_Z:
                    continue
                for x, y in _tiles(z, side, dlon, dlat):
                    t0 = time.perf_counter()
                    handle.feature.read_layer_tile(
                        type_slug="grid_cell",
                        z=z,
                        x=x,
                        y=y,
                        include_observation="population_total",
                        **kwargs,
                    )
                    timings.setdefault(z, {}).setdefault(label, []).append(
                        (time.perf_counter() - t0) * 1000
                    )
        zooms: dict[int, dict[str, float]] = {}
        for z, rows in sorted(timings.items()):
            zooms[z] = {
                f"{label}_{stat}": round(fn(ms), 1)
                for label, ms in rows.items()
                for stat, fn in (("median_ms", statistics.median), ("p95_ms", _p95))
            }
            print(f"  {kind} z{z:<2} {zooms[z]}", flush=True)
    native = [v["indicator_p95_ms"] for z, v in zooms.items() if z >= PYRAMID_NATIVE_Z]
    overview = [v["indicator_p95_ms"] for z, v in zooms.items() if z < PYRAMID_NATIVE_Z]
    return {
        "engine": kind,
        "cells": side * side,
        "build_s": round(build_s, 2),
        "blocks": built.blocks,
        "zooms": zooms,
        "within_budget": max(native) <= NATIVE_BUDGET_MS
        and max(overview) <= OVERVIEW_BUDGET_MS,
    }


def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 250_000
    kinds = os.environ.get("BENCH_ENGINES", "duckdb,postgres").split(",")
    if "postgres" in kinds and not os.environ.get("GHSCI_TEST_POSTGRES_DSN"):
        kinds.remove("postgres")
        print("GHSCI_TEST_POSTGRES_DSN unset — skipping the Postgres leg")
    ok = True
    for kind in kinds:
        print(f"{kind}: {n} cells", flush=True)
        result = _leg(kind, n)
        print(
            f"{kind}: build {result['build_s']} s, {result['blocks']} blocks, "
            f"within budget: {result['within_budget']}"
        )
        RESULTS.parent.mkdir(parents=True, exist_ok=True)
        with RESULTS.open("a") as fh:
            fh.write(json.dumps({"at": datetime.now(UTC).isoformat(), **result}) + "\n")
        ok = ok and result["within_budget"]
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
