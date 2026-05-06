"""Tier 2 — ``GhsPopLoader`` raster path unit tests (M7 slice 1).

Per ``docs/architecture/M7_PLAN.md`` slice 1: validate the
rasterio + rio-cogeo standardize step and the exactextract
to_curated step against synthetic raster fixtures.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box
from shapely.wkb import dumps as wkb_dumps

from ghsci.loaders.builtins.population import GhsPopLoader, GhsPopLoaderParams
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


def _make_synthetic_raster(
    path: Path,
    *,
    pixels: np.ndarray,
    origin: tuple[float, float] = (0.0, 4.0),
    pixel_size: float = 1.0,
    crs: str = "EPSG:4326",
    nodata: float | None = None,
) -> None:
    """Write a small GeoTIFF for tests.

    ``pixels`` is a 2D array (height, width). With default origin
    (0.0, 4.0) and pixel_size=1.0, a 4x4 raster covers the bbox
    ``(0, 0, 4, 4)``.
    """
    transform = from_origin(origin[0], origin[1], pixel_size, pixel_size)
    profile = {
        "driver": "GTiff",
        "height": pixels.shape[0],
        "width": pixels.shape[1],
        "count": 1,
        "dtype": pixels.dtype,
        "crs": crs,
        "transform": transform,
    }
    if nodata is not None:
        profile["nodata"] = nodata
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(pixels, 1)


def _make_cell_feature(
    bbox: tuple[float, float, float, float],
    *,
    record_ref: str,
    feature_type_id: FeatureTypeId,
    source_id: DataSourceId,
    ingestion_run_id: IngestionRunId,
) -> FeatureRow:
    """Build a FeatureRow for a grid_cell whose geometry is the
    given bbox in EPSG:4326 (the default cell CRS per
    ``05_DATA_PIPELINE.md`` "Standardized")."""
    geom = box(*bbox)
    now = datetime.now(UTC)
    return FeatureRow(
        id=FeatureId(uuid4()),
        feature_type_id=feature_type_id,
        type_slug="grid_cell",
        source_id=source_id,
        ingestion_run_id=ingestion_run_id,
        geometry_wkb_hex=wkb_dumps(geom).hex().upper(),
        name=None,
        source_record_ref=record_ref,
        attributes_json={},
        valid_from=now,
        valid_to=None,
        is_current=True,
        created_at=now,
    )


def _make_ctx(tmp_path: Path) -> LoaderContext:
    return LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "standardized",
        work_dir=tmp_path / "work",
        params={},
        started_at=datetime.now(UTC),
    )


@pytest.mark.unit
def test_format_auto_detects_tif_as_raster(tmp_path: Path) -> None:
    """``GhsPopLoaderParams.resolved_format`` reads the extension
    when ``format`` is unset."""
    p = GhsPopLoaderParams(source_path=str(tmp_path / "x.tif"))
    assert p.resolved_format() == "raster"

    p2 = GhsPopLoaderParams(source_path=str(tmp_path / "x.tiff"))
    assert p2.resolved_format() == "raster"

    p3 = GhsPopLoaderParams(source_path=str(tmp_path / "x.csv"))
    assert p3.resolved_format() == "csv"


@pytest.mark.unit
def test_format_explicit_overrides_extension(tmp_path: Path) -> None:
    p = GhsPopLoaderParams(source_path=str(tmp_path / "ambiguous.dat"), format="raster")
    assert p.resolved_format() == "raster"


@pytest.mark.unit
def test_format_unsupported_value_raises() -> None:
    with pytest.raises(ValueError, match="unsupported format"):
        GhsPopLoaderParams(source_path="/x.tif", format="netcdf")


@pytest.mark.unit
def test_format_unrecognized_extension_raises(tmp_path: Path) -> None:
    p = GhsPopLoaderParams(source_path=str(tmp_path / "x.shp"))
    with pytest.raises(ValueError, match="auto-detect"):
        p.resolved_format()


@pytest.mark.unit
def test_standardize_raster_produces_valid_cog_with_metadata(
    tmp_path: Path,
) -> None:
    """rio-cogeo's output is a valid COG (verifiable via
    ``cog_validate``) and our metadata captures CRS, nodata, dims."""
    from rio_cogeo.cogeo import cog_validate

    src_tif = tmp_path / "src.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array(
            [[1, 2, 3, 4], [5, 6, 7, 8], [9, 10, 11, 12], [13, 14, 15, 16]],
            dtype="float32",
        ),
        nodata=-1,
    )

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.raw_dir.mkdir()
    ctx.standardized_dir.mkdir()
    raw = GhsPopLoader().fetch_raw(ctx)
    std = GhsPopLoader().standardize(ctx, raw)

    assert std.contract == "raster_v1"
    assert std.metadata_json["format"] == "raster"
    assert std.metadata_json["crs"] == "EPSG:4326"
    assert std.metadata_json["nodata"] == -1.0
    assert std.metadata_json["band_count"] == 1
    assert std.metadata_json["width"] == 4
    assert std.metadata_json["height"] == 4

    valid, _, _ = cog_validate(str(std.path), quiet=True)
    assert valid, "rio-cogeo standardize produced a non-COG"


@pytest.mark.unit
def test_to_curated_raster_zonal_sum_per_cell(tmp_path: Path) -> None:
    """Synthesize a 4x4 raster of values 1..16 and 4 grid cells
    each covering a 2x2 quadrant; assert per-cell sums match
    hand-computed expectations.

    Pixel layout (row 0 is north — rasterio convention):
        y=4 ┌────┬────┬────┬────┐
            │  1 │  2 │  3 │  4 │
        y=3 ├────┼────┼────┼────┤
            │  5 │  6 │  7 │  8 │
        y=2 ├────┼────┼────┼────┤
            │  9 │ 10 │ 11 │ 12 │
        y=1 ├────┼────┼────┼────┤
            │ 13 │ 14 │ 15 │ 16 │
        y=0 └────┴────┴────┴────┘
            x=0  x=1  x=2  x=3  x=4

    Quadrants (each 2x2):
        NW (x∈[0,2], y∈[2,4]): 1+2+5+6 = 14
        NE (x∈[2,4], y∈[2,4]): 3+4+7+8 = 22
        SW (x∈[0,2], y∈[0,2]): 9+10+13+14 = 46
        SE (x∈[2,4], y∈[0,2]): 11+12+15+16 = 54
    """
    src_tif = tmp_path / "pop.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array(
            [[1, 2, 3, 4], [5, 6, 7, 8], [9, 10, 11, 12], [13, 14, 15, 16]],
            dtype="float32",
        ),
    )

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.raw_dir.mkdir()
    ctx.standardized_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    ftype = FeatureTypeId(uuid4())
    src_id = ctx.source_id
    run_id = ctx.ingestion_run_id

    cells = [
        _make_cell_feature(
            (0.0, 2.0, 2.0, 4.0),
            record_ref="nw",
            feature_type_id=ftype,
            source_id=src_id,
            ingestion_run_id=run_id,
        ),
        _make_cell_feature(
            (2.0, 2.0, 4.0, 4.0),
            record_ref="ne",
            feature_type_id=ftype,
            source_id=src_id,
            ingestion_run_id=run_id,
        ),
        _make_cell_feature(
            (0.0, 0.0, 2.0, 2.0),
            record_ref="sw",
            feature_type_id=ftype,
            source_id=src_id,
            ingestion_run_id=run_id,
        ),
        _make_cell_feature(
            (2.0, 0.0, 4.0, 2.0),
            record_ref="se",
            feature_type_id=ftype,
            source_id=src_id,
            ingestion_run_id=run_id,
        ),
    ]
    grid_result = LoaderRunResult(
        loader_cls=GhsPopLoader,
        spec=GhsPopLoader.__loader_spec__,  # type: ignore[attr-defined]
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": cells, "observations": [], "relationships": []},
    )

    batch = loader.to_curated(ctx, std, {"grid_cells": grid_result})

    by_cell = {
        # Map feature_id back to the cell's record_ref so we can
        # assert per-quadrant sums.
        next(c.source_record_ref for c in cells if c.id == obs.feature_id): (
            obs.value_numeric
        )
        for obs in batch.observations
    }
    assert by_cell == {
        "nw": pytest.approx(14.0),
        "ne": pytest.approx(22.0),
        "sw": pytest.approx(46.0),
        "se": pytest.approx(54.0),
    }


@pytest.mark.unit
def test_to_curated_raster_skips_all_nodata_cells(tmp_path: Path) -> None:
    """Per M7_PLAN.md slice 1 NoData policy: cells whose intersected
    pixels are ALL nodata produce NO observation row.

    Setup: 4x4 raster with two halves — left half = valid values
    1..8, right half = all nodata (-1). Two cells: left covers
    valid pixels (sum=1+2+5+6=14 over the NW quadrant), right
    covers all-nodata pixels (no observation).
    """
    src_tif = tmp_path / "halfnodata.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array(
            [
                [1, 2, -1, -1],
                [5, 6, -1, -1],
                [9, 10, -1, -1],
                [13, 14, -1, -1],
            ],
            dtype="float32",
        ),
        nodata=-1,
    )

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.raw_dir.mkdir()
    ctx.standardized_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    ftype = FeatureTypeId(uuid4())
    cells = [
        _make_cell_feature(
            (0.0, 2.0, 2.0, 4.0),
            record_ref="nw_valid",
            feature_type_id=ftype,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
        ),
        _make_cell_feature(
            (2.0, 2.0, 4.0, 4.0),
            record_ref="ne_all_nodata",
            feature_type_id=ftype,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
        ),
    ]
    grid_result = LoaderRunResult(
        loader_cls=GhsPopLoader,
        spec=GhsPopLoader.__loader_spec__,  # type: ignore[attr-defined]
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": cells, "observations": [], "relationships": []},
    )

    batch = loader.to_curated(ctx, std, {"grid_cells": grid_result})

    # Only the valid-pixel cell produces an observation.
    assert len(batch.observations) == 1
    assert batch.observations[0].feature_id == cells[0].id
    assert batch.observations[0].value_numeric == pytest.approx(14.0)
