"""Tier 3 — ``GhsPopLoader._curated_from_raster`` performance baseline.

Per ``docs/architecture/M7_PLAN.md`` slice 4: pin a wall-clock
budget for the zonal-stats step so we catch regressions when M9+
introduces optimizations or alternative engines.

Scale chosen for a smoke baseline rather than a full 1M-cell city
benchmark — that lands as a tier-5 marquee test in the M9+ window
once the production ingestion path is exercised against real
GHS-POP tiles. The 100k-cell baseline here is the smallest
fixture that exercises the geopandas reprojection batch + the
exactextract per-feature loop at non-trivial cardinality.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box
from shapely.wkb import dumps as wkb_dumps

from ghsci.loaders.builtins.population import GhsPopLoader
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureRow

# ~100K cells over a ~10M-pixel raster. Budget < 30s on commodity
# hardware. If you're running on an underpowered VM and seeing
# flakes here, that's signal — not a license to widen the budget.
_GRID_DIM = 316  # 316×316 = 99_856 cells
_RASTER_PIXELS_PER_CELL = 10  # raster is 3160×3160 = ~10M pixels
_BUDGET_SECONDS = 30.0


def _build_fixture(
    tmp_path: Path,
) -> tuple[
    GhsPopLoader,
    LoaderContext,
    list[FeatureRow],
]:
    """Build a 316×316 cell grid + 3160×3160 raster fixture and
    drive it through fetch_raw + standardize. Returns the loader,
    context, and cell list ready for to_curated."""
    raster_path = tmp_path / "perf_pop.tif"
    pixels = np.ones(
        (_GRID_DIM * _RASTER_PIXELS_PER_CELL, _GRID_DIM * _RASTER_PIXELS_PER_CELL),
        dtype="float32",
    )
    with rasterio.open(
        raster_path,
        "w",
        driver="GTiff",
        height=pixels.shape[0],
        width=pixels.shape[1],
        count=1,
        dtype=pixels.dtype,
        crs="EPSG:4326",
        transform=from_origin(0.0, _GRID_DIM, 0.1, 0.1),
    ) as dst:
        dst.write(pixels, 1)

    project_id = ProjectId(uuid4())
    source_id = DataSourceId(uuid4())
    run_id = IngestionRunId(uuid4())
    ftype = FeatureTypeId(uuid4())
    cells: list[FeatureRow] = []
    now = datetime.now(UTC)
    for ix in range(_GRID_DIM):
        for iy in range(_GRID_DIM):
            geom = box(ix, iy, ix + 1, iy + 1)
            cells.append(
                FeatureRow(
                    id=FeatureId(uuid4()),
                    feature_type_id=ftype,
                    type_slug="grid_cell",
                    source_id=source_id,
                    ingestion_run_id=run_id,
                    geometry_wkb_hex=wkb_dumps(geom).hex().upper(),
                    name=None,
                    source_record_ref=f"cell_{ix}_{iy}",
                    attributes_json={},
                    valid_from=now,
                    valid_to=None,
                    is_current=True,
                    created_at=now,
                )
            )

    ctx = LoaderContext(
        project_id=project_id,
        source_id=source_id,
        ingestion_run_id=run_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "standardized",
        work_dir=tmp_path / "work",
        params={"source_path": str(raster_path)},
        started_at=now,
    )
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)
    # Stash std on the loader so the test reads the same instance.
    loader._perf_test_std = std  # type: ignore[attr-defined]
    return loader, ctx, cells


@pytest.mark.performance
def test_curated_from_raster_100k_cells_under_budget(tmp_path: Path) -> None:
    """Smoke baseline: ~100k-cell grid + ~10M-pixel raster zonal
    stats completes in under 30s. Catches regressions in the
    geopandas reprojection batch or the exactextract feature
    loop. Real city-scale (1M cells) is a tier-5 marquee in
    M9+."""
    loader, ctx, cells = _build_fixture(tmp_path)
    grid_result = LoaderRunResult(
        loader_cls=GhsPopLoader,
        spec=GhsPopLoader.__loader_spec__,  # type: ignore[attr-defined]
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": cells, "observations": [], "relationships": []},
    )

    std = loader._perf_test_std  # type: ignore[attr-defined]

    start = time.monotonic()
    batch = loader.to_curated(ctx, std, {"grid_cells": grid_result})
    elapsed = time.monotonic() - start

    assert elapsed < _BUDGET_SECONDS, (
        f"to_curated took {elapsed:.2f}s for {len(cells)} cells; "
        f"budget is {_BUDGET_SECONDS}s. Investigate whether the "
        "regression is in geopandas reprojection, exactextract, "
        "or the per-row pandas iteration."
    )
    assert len(batch.observations) == len(cells)
    # Each cell covers 100 raster pixels of value 1 → sum=100.
    assert all(obs.value_numeric == pytest.approx(100.0) for obs in batch.observations)
