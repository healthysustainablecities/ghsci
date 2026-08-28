# ruff: noqa: T201
"""What generation snapshots cost to write, and what they buy to read.

Two questions, because the analytics lane is a trade and both halves have to
be stated:

  export  — how long the extra materialization pass adds to an indicator run,
            and how much disk a generation costs. This is the price.
  query   — the same analytical question answered from the snapshot versus
            from the store. This is what the price buys.

Both engines are measured. The DuckDB leg builds a synthetic project in a temp
directory; the Postgres leg needs a live PostGIS and is skipped without
``GHSCI_TEST_POSTGRES_DSN``.

Usage (venv python):
  python bench/bench_snapshots.py 50000
  GHSCI_TEST_POSTGRES_DSN=postgresql://postgres@127.0.0.1:55432/bench \\
      python bench/bench_snapshots.py 200000

Results append to bench/results/snapshots.jsonl (one JSON object per run).
"""

from __future__ import annotations

import json
import os
import struct
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
RESULTS = BENCH_DIR / "results" / "snapshots.jsonl"
sys.path.insert(0, str(BENCH_DIR.parent / "src"))
sys.path.insert(0, str(BENCH_DIR.parent))

from ghsci.analytics import open_generation_snapshot  # noqa: E402
from ghsci.loaders.types import CuratedWriteBatch  # noqa: E402
from ghsci.spatial.snapshots import (  # noqa: E402
    SnapshotLayerSpec,
    materialize_generation_snapshots,
    snapshots_root,
)
from ghsci.storage.ids import FeatureId, new_row_id  # noqa: E402
from ghsci.storage.interfaces.feature import FeatureWrite  # noqa: E402
from ghsci.storage.interfaces.observation import ObservationWrite  # noqa: E402
from tests._support.backends import (  # noqa: E402
    ingestion_run,
    open_backend,
    open_project,
)

GENERATION = "00000000-0000-7000-8000-00000000bench"
LAYERS = (SnapshotLayerSpec("grid_cell", include_observation="population_total"),)


def record(row: dict) -> None:
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    with RESULTS.open("a") as stream:
        stream.write(json.dumps(row) + "\n")
    print(json.dumps(row))


def cell_wkb(index: int) -> str:
    """A distinct 100 m-ish square per cell, as plain WKB hex."""
    x = 12.35 + (index % 500) * 0.0006
    y = 41.80 + (index // 500) * 0.00045
    ring = [
        (x, y),
        (x + 0.0006, y),
        (x + 0.0006, y + 0.00045),
        (x, y + 0.00045),
        (x, y),
    ]
    body = struct.pack("<BII", 1, 3, 1) + struct.pack("<I", len(ring))
    for px, py in ring:
        body += struct.pack("<dd", px, py)
    return body.hex()


def seed(backend, cells: int) -> None:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "GHS-POP",
            "attribution": "x",
            "license": "CC-BY-4.0",
            "citations": ["x"],
        },
    )
    run = ingestion_run(backend)
    now = datetime.now(UTC)
    # Seeded through `apply_curated_write_batch`, not the lower-level
    # `bulk_insert_features`, because that is the seam a loader actually uses —
    # and it is also where the post-write ANALYZE lives. Measured on this
    # bench at 50k cells: seeding through the low-level port left Postgres with
    # `reltuples = -1` and the layer export planned an unbounded nested loop
    # over the observation join, taking 159 s. The same export after a 0.11 s
    # ANALYZE takes 0.09 s. A bench that skipped the production path would have
    # published that 159 s as the cost of the feature.
    window = 50_000
    for start in range(0, cells, window):
        stop = min(start + window, cells)
        features = [
            FeatureWrite(
                id=FeatureId(new_row_id()),
                feature_type_id=ftype.id,
                type_slug="grid_cell",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=cell_wkb(index),
                source_record_ref=f"cell-{index}",
                valid_from=now,
            )
            for index in range(start, stop)
        ]
        backend.apply_curated_write_batch(
            CuratedWriteBatch(
                features=features,
                observations=[
                    ObservationWrite(
                        feature_id=feature.id,
                        source_id=source.id,
                        ingestion_run_id=run,
                        attribute_key="population_total",
                        value_type="numeric",
                        value_numeric=float(start + offset % 997),
                        unit="people",
                        valid_from=now,
                    )
                    for offset, feature in enumerate(features)
                ],
            )
        )


#: The analytical question, phrased once so both lanes answer the same thing.
QUESTION_SNAPSHOT = (
    "SELECT count(*), sum(population_total), "
    "sum(population_total) / count(*) FROM grid_cell "
    "WHERE population_total IS NOT NULL"
)


def measure(kind: str, cells: int) -> dict:
    with tempfile.TemporaryDirectory() as home:
        root = Path(home) / "artifacts"
        with open_backend(kind, Path(home) / "store") as backend:
            project = open_project(backend).backend
            t0 = time.perf_counter()
            seed(project, cells)
            seed_s = time.perf_counter() - t0

            t0 = time.perf_counter()
            materialize_generation_snapshots(
                project_backend=project,
                artifact_root=root,
                data_generation=GENERATION,
                phase="geometry",
                layers=LAYERS,
            )
            geometry_s = time.perf_counter() - t0

            t0 = time.perf_counter()
            materialize_generation_snapshots(
                project_backend=project,
                artifact_root=root,
                data_generation=GENERATION,
                phase="results",
                layers=LAYERS,
            )
            results_s = time.perf_counter() - t0

            # The store's answer to the same question, through the port the
            # API would use — this is the lane the snapshot replaces.
            t0 = time.perf_counter()
            values = project.observation.list_current_values(
                attribute_key="population_total", feature_type_slug="grid_cell"
            )
            store_total = sum(v for v in values.values() if v is not None)
            store_s = time.perf_counter() - t0

        directory = snapshots_root(root) / GENERATION
        sizes = {p.name: p.stat().st_size for p in sorted(directory.glob("*.parquet"))}

        snapshot = open_generation_snapshot(root)
        t0 = time.perf_counter()
        with snapshot.session() as con:
            count, snapshot_total, _mean = con.execute(QUESTION_SNAPSHOT).fetchone()
        snapshot_s = time.perf_counter() - t0

    assert count == cells, f"snapshot lost rows: {count} != {cells}"
    assert abs(snapshot_total - store_total) < 1e-6, (
        f"snapshot and store disagree: {snapshot_total} vs {store_total}"
    )
    return {
        "backend": kind,
        "cells": cells,
        "seed_s": round(seed_s, 3),
        "export_geometry_s": round(geometry_s, 3),
        "export_results_s": round(results_s, 3),
        "export_total_s": round(geometry_s + results_s, 3),
        "bytes": sizes,
        "bytes_total": sum(sizes.values()),
        "query_store_s": round(store_s, 4),
        "query_snapshot_s": round(snapshot_s, 4),
        "query_speedup": round(store_s / snapshot_s, 2) if snapshot_s else None,
    }


def main() -> None:
    cells = int(sys.argv[1]) if len(sys.argv) > 1 else 50_000
    kinds = ["duckdb"]
    if os.environ.get("GHSCI_TEST_POSTGRES_DSN"):
        kinds.append("postgres")
    else:
        print("GHSCI_TEST_POSTGRES_DSN unset — skipping the Postgres leg")
    for kind in kinds:
        record(measure(kind, cells))


if __name__ == "__main__":
    main()
