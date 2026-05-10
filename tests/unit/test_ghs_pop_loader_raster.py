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
def test_format_resolves_directory_as_raster(tmp_path: Path) -> None:
    """A directory of GeoTIFFs auto-detects as ``raster``."""
    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir()
    p = GhsPopLoaderParams(source_path=str(tiles_dir))
    assert p.resolved_format() == "raster"


@pytest.mark.unit
def test_source_fingerprint_directory_changes_with_any_tile(tmp_path: Path) -> None:
    """``source_fingerprint`` over a tile directory MUST change when
    any tile's bytes change. Without this, a re-apply with one
    swapped tile would silently reuse a stale ingestion_run."""
    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir()
    _make_synthetic_raster(
        tiles_dir / "left.tif",
        pixels=np.array([[1, 2], [3, 4]], dtype="float32"),
        origin=(0.0, 2.0),
        pixel_size=1.0,
    )
    _make_synthetic_raster(
        tiles_dir / "right.tif",
        pixels=np.array([[5, 6], [7, 8]], dtype="float32"),
        origin=(2.0, 2.0),
        pixel_size=1.0,
    )

    fp1 = GhsPopLoader.source_fingerprint({"source_path": str(tiles_dir)})
    fp1_again = GhsPopLoader.source_fingerprint({"source_path": str(tiles_dir)})
    assert fp1 == fp1_again

    _make_synthetic_raster(
        tiles_dir / "right.tif",
        pixels=np.array([[5, 6], [7, 99]], dtype="float32"),
        origin=(2.0, 2.0),
        pixel_size=1.0,
    )
    fp2 = GhsPopLoader.source_fingerprint({"source_path": str(tiles_dir)})
    assert fp1 != fp2


@pytest.mark.unit
def test_source_fingerprint_directory_rejects_empty_dir(tmp_path: Path) -> None:
    """Empty directory → loud ``FileNotFoundError`` from
    ``_collect_tile_paths`` (reraised through source_fingerprint)."""
    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir()
    with pytest.raises(FileNotFoundError, match="no .tif"):
        GhsPopLoader.source_fingerprint({"source_path": str(tiles_dir)})


@pytest.mark.unit
def test_standardize_mosaics_two_horizontal_tiles(tmp_path: Path) -> None:
    """Two side-by-side 2×2 tiles produce a standardized COG whose
    extent is the union and whose pixel values match concatenation.

    Layout (each tile 2×2 pixels of pixel_size=1.0):
        Left  origin (x=0, y=2): [[1,2],[3,4]]    extent (0,0)-(2,2)
        Right origin (x=2, y=2): [[5,6],[7,8]]    extent (2,0)-(4,2)
        Mosaic                 : [[1,2,5,6],[3,4,7,8]]  (0,0)-(4,2)
    """
    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir()
    _make_synthetic_raster(
        tiles_dir / "left.tif",
        pixels=np.array([[1, 2], [3, 4]], dtype="float32"),
        origin=(0.0, 2.0),
        pixel_size=1.0,
    )
    _make_synthetic_raster(
        tiles_dir / "right.tif",
        pixels=np.array([[5, 6], [7, 8]], dtype="float32"),
        origin=(2.0, 2.0),
        pixel_size=1.0,
    )

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(tiles_dir)
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    assert raw.metadata_json["tile_count"] == 2
    assert {t["name"] for t in raw.metadata_json["tiles"]} == {
        "left.tif",
        "right.tif",
    }

    std = loader.standardize(ctx, raw)
    assert std.metadata_json["tile_count"] == 2
    assert std.metadata_json["width"] == 4
    assert std.metadata_json["height"] == 2

    with rasterio.open(std.path) as ds:
        arr = ds.read(1)
    expected = np.array([[1, 2, 5, 6], [3, 4, 7, 8]], dtype="float32")
    np.testing.assert_array_equal(arr, expected)
    assert not list(ctx.standardized_dir.glob("*.mosaic_tmp.tif"))


@pytest.mark.unit
def test_to_curated_mosaic_zonal_stats_match_pre_merged(tmp_path: Path) -> None:
    """A mosaic input produces the same observations as the
    equivalent pre-merged single raster — proves the mosaic step
    doesn't introduce drift in zonal stats.

    Reuses the slice-1 4×4 layout split into two horizontal halves;
    expected sums {nw:14, ne:22, sw:46, se:54}.
    """
    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir()
    _make_synthetic_raster(
        tiles_dir / "left.tif",
        pixels=np.array([[1, 2], [5, 6], [9, 10], [13, 14]], dtype="float32"),
        origin=(0.0, 4.0),
        pixel_size=1.0,
    )
    _make_synthetic_raster(
        tiles_dir / "right.tif",
        pixels=np.array([[3, 4], [7, 8], [11, 12], [15, 16]], dtype="float32"),
        origin=(2.0, 4.0),
        pixel_size=1.0,
    )

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(tiles_dir)
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    ftype = FeatureTypeId(uuid4())
    cells = [
        _make_cell_feature(
            (0.0, 2.0, 2.0, 4.0),
            record_ref="nw",
            feature_type_id=ftype,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
        ),
        _make_cell_feature(
            (2.0, 2.0, 4.0, 4.0),
            record_ref="ne",
            feature_type_id=ftype,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
        ),
        _make_cell_feature(
            (0.0, 0.0, 2.0, 2.0),
            record_ref="sw",
            feature_type_id=ftype,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
        ),
        _make_cell_feature(
            (2.0, 0.0, 4.0, 2.0),
            record_ref="se",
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

    by_cell = {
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


# ---- Slice 3: CRS handling + NoData policy --------------------


@pytest.mark.unit
def test_to_curated_raster_in_projected_crs_and_cells_in_4326(tmp_path: Path) -> None:
    """Cross-CRS reprojection: raster in EPSG:32633 (UTM zone 33N,
    meters) and cells in EPSG:4326 (degrees) must produce correct
    zonal sums. Without proper reprojection the cell footprints
    would land outside the raster extent (different CRS = different
    coordinate magnitudes) and emit zero observations.

    Setup:
    - Raster origin (500_000, 4_500_000) in EPSG:32633, 1m pixels,
      4×4 grid of value=1.
    - Two grid cells in EPSG:4326 covering halves of that raster's
      footprint (computed via reprojection so they actually overlap).

    Each cell should sum to 8 (half the raster, 8 pixels of value 1).
    """
    from pyproj import Transformer

    src_tif = tmp_path / "utm.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.ones((4, 4), dtype="float32"),
        origin=(500_000.0, 4_500_004.0),
        pixel_size=1.0,
        crs="EPSG:32633",
    )

    # Compute cell bounds in 4326 that map to the raster's halves.
    transformer = Transformer.from_crs("EPSG:32633", "EPSG:4326", always_xy=True)

    # Raster extent in UTM: x ∈ [500_000, 500_004], y ∈ [4_500_000, 4_500_004].
    # Split horizontally: left half x ∈ [500_000, 500_002], right half x ∈ [500_002, 500_004].
    def _bbox_in_4326(
        x0: float, y0: float, x1: float, y1: float
    ) -> tuple[float, float, float, float]:
        ll = transformer.transform(x0, y0)
        ur = transformer.transform(x1, y1)
        return (ll[0], ll[1], ur[0], ur[1])

    left_bbox = _bbox_in_4326(500_000, 4_500_000, 500_002, 4_500_004)
    right_bbox = _bbox_in_4326(500_002, 4_500_000, 500_004, 4_500_004)

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)
    assert std.metadata_json["crs"] == "EPSG:32633"

    ftype = FeatureTypeId(uuid4())
    cells = [
        _make_cell_feature(
            left_bbox,
            record_ref="left",
            feature_type_id=ftype,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
        ),
        _make_cell_feature(
            right_bbox,
            record_ref="right",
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

    by_cell = {
        next(
            c.source_record_ref for c in cells if c.id == obs.feature_id
        ): obs.value_numeric
        for obs in batch.observations
    }
    # Each half = 8 pixels × 1 = 8. Allow tiny FP slop from reprojection.
    assert by_cell["left"] == pytest.approx(8.0, abs=0.01)
    assert by_cell["right"] == pytest.approx(8.0, abs=0.01)


@pytest.mark.unit
def test_to_curated_raster_mixed_nodata_cell_sums_valid_pixels_only(
    tmp_path: Path,
) -> None:
    """Cell whose footprint covers some valid + some nodata pixels
    sums the valid pixels only. exactextract handles this natively;
    test guards against accidental regression if we ever change
    ops or include zero-coverage cells.

    4×4 raster: top-left 2×2 = valid (1,2,5,6); rest = nodata (-1).
    Cell covers the full extent → sum = 1+2+5+6 = 14, not the
    16-pixel sum that a naive count*mean would produce.
    """
    src_tif = tmp_path / "mixed.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array(
            [
                [1, 2, -1, -1],
                [5, 6, -1, -1],
                [-1, -1, -1, -1],
                [-1, -1, -1, -1],
            ],
            dtype="float32",
        ),
        nodata=-1,
    )

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    ftype = FeatureTypeId(uuid4())
    cells = [
        _make_cell_feature(
            (0.0, 0.0, 4.0, 4.0),
            record_ref="full_extent",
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

    assert len(batch.observations) == 1
    # 1+2+5+6 = 14. NOT the count*mean (4*~3.5 = ~14, coincidentally —
    # use a more discriminating fixture if regressing): the valid
    # 2x2 block has sum 14, so we explicitly assert that exact value.
    assert batch.observations[0].value_numeric == pytest.approx(14.0)


@pytest.mark.unit
def test_standardize_raster_crs_mismatch_routes_to_quarantine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CRS validation gate: when expectations declare
    ``expected_source_crs`` and the COG's CRS differs, standardize
    raises ``ExpectationSuiteFailed`` with diagnostic context that
    surfaces the mismatch. The runner translates this into a
    failed ingestion_run with the same context attached.

    This lands the slice 3 acceptance — true per-record quarantine
    routing requires expanding CuratedWriteBatch and is a v1.x
    follow-up. Until then, the run-level failure with explicit
    ``error_code='crs_mismatch'`` context is the equivalent
    operator signal.
    """
    from ghsci.loaders.builtins import population as pop_module
    from ghsci.storage.errors import ExpectationSuiteFailed

    # Patch the expectation set's expected_source_crs via subclass
    # so the check fires for this test only (default is None).
    monkeypatch.setattr(
        pop_module.GhsPopLoader,
        "_expected_source_crs",
        staticmethod(lambda: "ESRI:54009"),
    )

    src_tif = tmp_path / "wrong_crs.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.ones((2, 2), dtype="float32"),
        crs="EPSG:4326",  # mismatch — expected is ESRI:54009.
    )

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    with pytest.raises(ExpectationSuiteFailed) as excinfo:
        loader.standardize(ctx, raw)
    assert excinfo.value.context["error_code"] == "crs_mismatch"
    assert excinfo.value.context["actual_crs"] == "EPSG:4326"
    assert excinfo.value.context["expected_crs"] == "ESRI:54009"


@pytest.mark.unit
def test_standardize_raster_crs_match_passes_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sanity counterpart to the mismatch test: when the COG's CRS
    matches expectations, standardize completes normally."""
    from ghsci.loaders.builtins import population as pop_module

    monkeypatch.setattr(
        pop_module.GhsPopLoader,
        "_expected_source_crs",
        staticmethod(lambda: "EPSG:4326"),
    )

    src_tif = tmp_path / "match_crs.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.ones((2, 2), dtype="float32"),
        crs="EPSG:4326",
    )

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)
    assert std.metadata_json["crs"] == "EPSG:4326"


# ---- Slice 4: robustness gates -------------------------------------


@pytest.mark.unit
def test_to_curated_raster_empty_observations_does_not_trip_sum_gate(
    tmp_path: Path,
) -> None:
    """All-nodata raster (project bbox over open ocean) → 0
    observations. The sum-gate is skipped (the runner's
    ``expected_min_observations=1`` catches the empty case);
    ensures we don't double-fail or mis-attribute an empty-
    observation run as a sum-gate violation."""
    src_tif = tmp_path / "ocean.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.full((4, 4), -1, dtype="float32"),
        nodata=-1,
    )

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    ftype = FeatureTypeId(uuid4())
    cells = [
        _make_cell_feature(
            (0.0, 0.0, 4.0, 4.0),
            record_ref="ocean_cell",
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

    # MUST NOT raise — the runner's min_observations gate is
    # responsible for the empty-result failure.
    batch = loader.to_curated(ctx, std, {"grid_cells": grid_result})
    assert batch.observations == []


@pytest.mark.unit
def test_to_curated_raster_zero_sum_aggregate_raises_value_out_of_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the loader produces observations but their sum is non-
    positive, ``ExpectationSuiteFailed`` fires with
    ``error_code='value_out_of_range'``. Mirrors the legacy sanity
    gate that exits when ``population_grid.pop_est.sum() <= 0``."""
    from ghsci.loaders.builtins import population as pop_module
    from ghsci.storage.errors import ExpectationSuiteFailed

    # Default min is 0.0 (must be strictly positive). Synthesize an
    # all-zero raster (valid pixels but value=0) so observations
    # exist but their sum is exactly 0.
    src_tif = tmp_path / "all_zero.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.zeros((4, 4), dtype="float32"),
    )

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    ftype = FeatureTypeId(uuid4())
    cells = [
        _make_cell_feature(
            (0.0, 0.0, 4.0, 4.0),
            record_ref="zero",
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

    with pytest.raises(ExpectationSuiteFailed) as excinfo:
        loader.to_curated(ctx, std, {"grid_cells": grid_result})
    assert excinfo.value.context["error_code"] == "value_out_of_range"
    assert excinfo.value.context["total_population"] == pytest.approx(0.0)
    assert excinfo.value.context["expected_min_total_population"] == pytest.approx(0.0)
    assert excinfo.value.context["observation_count"] == 1

    # Disable the gate (negative threshold) and verify the same
    # input now passes — proves the gate is configurable.
    monkeypatch.setattr(
        pop_module.GhsPopLoader,
        "_expected_min_total_population",
        staticmethod(lambda: -1.0),
    )
    batch = loader.to_curated(ctx, std, {"grid_cells": grid_result})
    assert len(batch.observations) == 1
    assert batch.observations[0].value_numeric == pytest.approx(0.0)


# ---- M7 review-round-1 regressions -------------------------------


@pytest.mark.unit
def test_curated_from_raster_uses_crs_equals_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (M7 review #1): the CRS reprojection guard used
    raw string equality before fix #1. With ``str(gdf.crs)`` and
    ``raster_crs_str`` differing in capitalisation/format for the
    same logical CRS, the cells would either be needlessly
    reprojected (waste) or skip a required reprojection (silent
    wrong sums).

    Drive: monkeypatch _crs_equals to record its call args, run the
    raster path with cells in the same CRS as the raster, and
    assert _crs_equals was called with both strings (not bypassed
    by raw equality)."""
    from ghsci.loaders.builtins import population as pop_module

    captured: list[tuple[str | None, str | None]] = []
    real = pop_module._crs_equals

    def _spy(a: str | None, b: str | None) -> bool:
        captured.append((a, b))
        return real(a, b)

    monkeypatch.setattr(pop_module, "_crs_equals", _spy)

    src_tif = tmp_path / "src.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.ones((2, 2), dtype="float32"),
        crs="EPSG:4326",
    )
    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    ftype = FeatureTypeId(uuid4())
    cells = [
        _make_cell_feature(
            (0.0, 0.0, 2.0, 2.0),
            record_ref="c",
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
    loader.to_curated(ctx, std, {"grid_cells": grid_result})

    assert captured, (
        "_crs_equals was not invoked from _curated_from_raster; "
        "the CRS reprojection guard fell back to raw string equality"
    )


@pytest.mark.unit
def test_to_curated_raster_band_param_selects_correct_band(
    tmp_path: Path,
) -> None:
    """Regression (M7 review #2): ``raster_band`` param was
    declared but never plumbed into exact_extract — multi-band
    inputs silently always read band 1.

    Drive: write a 2-band raster (band 1 = ones, band 2 = tens),
    run zonal stats over a single cell with raster_band=2, assert
    the sum matches the band-2 values."""
    src_tif = tmp_path / "twoband.tif"
    transform = from_origin(0.0, 2.0, 1.0, 1.0)
    band1 = np.ones((2, 2), dtype="float32")
    band2 = np.full((2, 2), 10.0, dtype="float32")
    with rasterio.open(
        src_tif,
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=2,
        dtype=band1.dtype,
        crs="EPSG:4326",
        transform=transform,
    ) as dst:
        dst.write(band1, 1)
        dst.write(band2, 2)

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.params["raster_band"] = 2
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)
    assert std.metadata_json["band_count"] == 2

    ftype = FeatureTypeId(uuid4())
    cells = [
        _make_cell_feature(
            (0.0, 0.0, 2.0, 2.0),
            record_ref="c",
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
    assert len(batch.observations) == 1
    # 4 band-2 pixels of value 10 → sum = 40.
    assert batch.observations[0].value_numeric == pytest.approx(40.0)


@pytest.mark.unit
def test_to_curated_raster_band_param_out_of_range_raises(
    tmp_path: Path,
) -> None:
    """Operator-supplied ``raster_band`` outside the file's actual
    band count fails loud with a clear diagnostic, rather than
    silently propagating an exactextract internal error."""
    src_tif = tmp_path / "single.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.ones((2, 2), dtype="float32"),
    )
    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.params["raster_band"] = 5
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    ftype = FeatureTypeId(uuid4())
    cells = [
        _make_cell_feature(
            (0.0, 0.0, 2.0, 2.0),
            record_ref="c",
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
    with pytest.raises(ValueError, match="raster_band=5"):
        loader.to_curated(ctx, std, {"grid_cells": grid_result})


@pytest.mark.unit
def test_standardize_raster_nodata_override_applied_to_cog(
    tmp_path: Path,
) -> None:
    """Regression (M7 review #4): operator-supplied
    ``raster_nodata`` was being recorded in metadata but NOT
    written into the COG, so exactextract still saw the (wrong)
    embedded nodata. Fix: override is rewritten into the source
    before cog_translate.

    Drive: write a raster with nodata=999 embedded but the value
    -1 actually present in some pixels; set raster_nodata=-1 to
    override; assert the standardized COG carries -1 (and
    downstream zonal stats correctly skip the -1 pixels)."""
    src_tif = tmp_path / "wrong_embedded.tif"
    pixels = np.array(
        [[1.0, 2.0], [-1.0, -1.0]],
        dtype="float32",
    )
    transform = from_origin(0.0, 2.0, 1.0, 1.0)
    with rasterio.open(
        src_tif,
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=1,
        dtype=pixels.dtype,
        crs="EPSG:4326",
        transform=transform,
        nodata=999.0,  # wrong — actual nodata sentinel in data is -1.
    ) as dst:
        dst.write(pixels, 1)

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.params["raster_nodata"] = -1.0
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    # COG carries the override, not the wrong embedded value.
    with rasterio.open(std.path) as ds:
        assert ds.nodata == -1.0

    ftype = FeatureTypeId(uuid4())
    cells = [
        _make_cell_feature(
            (0.0, 0.0, 2.0, 2.0),
            record_ref="c",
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
    # Only the 2 valid pixels (1+2) contribute; the two -1 cells
    # are now correctly classified as nodata.
    assert batch.observations[0].value_numeric == pytest.approx(3.0)


@pytest.mark.unit
def test_exactextract_band_idx_is_one_indexed_contract(tmp_path: Path) -> None:
    """Pin the exactextract API contract we depend on:
    ``RasterioRasterSource`` accepts ``band_idx`` as a 1-based
    index. A future minor-version change to the Python binding
    (e.g. adopting 0-based here) would silently flip band
    selection by one for every multi-band ingestion. Pin the
    expectation here so the regression surfaces at unit-test
    time rather than at production data-corruption time."""
    import geopandas as gpd
    from exactextract import exact_extract
    from exactextract.raster import RasterioRasterSource

    src_tif = tmp_path / "twoband.tif"
    transform = from_origin(0.0, 2.0, 1.0, 1.0)
    with rasterio.open(
        src_tif,
        "w",
        driver="GTiff",
        height=2,
        width=2,
        count=2,
        dtype="float32",
        crs="EPSG:4326",
        transform=transform,
    ) as dst:
        dst.write(np.full((2, 2), 1.0, dtype="float32"), 1)
        dst.write(np.full((2, 2), 10.0, dtype="float32"), 2)

    gdf = gpd.GeoDataFrame(
        {"i": [0]}, geometry=[box(0.0, 0.0, 2.0, 2.0)], crs="EPSG:4326"
    )
    with rasterio.open(src_tif) as ds:
        r1 = exact_extract(
            rast=RasterioRasterSource(ds, band_idx=1),
            vec=gdf,
            ops=["sum"],
            output="pandas",
        )
        r2 = exact_extract(
            rast=RasterioRasterSource(ds, band_idx=2),
            vec=gdf,
            ops=["sum"],
            output="pandas",
        )
    assert float(r1["sum"][0]) == pytest.approx(4.0), (
        "exactextract RasterioRasterSource(band_idx=1) is no longer "
        "1-indexed; GhsPopLoader's raster_band plumbing needs review"
    )
    assert float(r2["sum"][0]) == pytest.approx(40.0)


@pytest.mark.unit
def test_bulk_insert_features_collision_with_retired_uses_fresh_uuid(
    tmp_path: Path,
) -> None:
    """Round-2 regression: when a deterministic id (uuid5) collides
    with a row already in the feature table — current OR retired —
    bulk_insert_features falls back to a fresh uuid4 for the new
    row. Without this, DuckDB raises a PK constraint and memory
    silently overwrites the existing row.

    Drive against the memory backend: insert a row with id=X,
    re-insert with the same identity AND id=X but different
    content; assert the new row has id ≠ X and the prior row is
    retired with id=X intact."""
    from ghsci.storage.ids import (
        DataSourceId as _DSId,
    )
    from ghsci.storage.ids import (
        FeatureId as _FId,
    )
    from ghsci.storage.ids import (
        FeatureTypeId as _FTId,
    )
    from ghsci.storage.ids import (
        IngestionRunId as _RId,
    )
    from ghsci.storage.interfaces.feature import FeatureWrite
    from ghsci.storage.memory.feature import InMemoryFeatureRepository

    repo = InMemoryFeatureRepository()
    deterministic_id = _FId(uuid4())
    ftype = _FTId(uuid4())
    src = _DSId(uuid4())

    base = FeatureWrite(
        id=deterministic_id,
        feature_type_id=ftype,
        type_slug="grid_cell",
        source_id=src,
        ingestion_run_id=_RId(uuid4()),
        geometry_wkb_hex=wkb_dumps(box(0.0, 0.0, 1.0, 1.0)).hex().upper(),
        source_record_ref="cell_0_0",
        valid_from=datetime.now(UTC),
    )
    [first] = repo.bulk_insert_features([base])
    assert first.id == deterministic_id
    assert first.is_current

    different_content = base.model_copy(
        update={"geometry_wkb_hex": wkb_dumps(box(0.0, 0.0, 2.0, 2.0)).hex().upper()}
    )
    [second] = repo.bulk_insert_features([different_content])
    assert second.id != deterministic_id, (
        "bulk_insert_features reused the deterministic id of the just-"
        "retired row; would PK-collide on DuckDB"
    )

    # Retired row preserved at its original id with is_current=False.
    retired = repo._rows[deterministic_id]  # noqa: SLF001
    assert retired.is_current is False
    assert retired.id == deterministic_id


@pytest.mark.unit
def test_expected_source_crs_reads_via_loader_spec_channel() -> None:
    """Regression (M7 review #5): ``_expected_source_crs`` and
    ``_expected_min_total_population`` should read via the same
    ``spec.expectation_set()`` channel the runner gate uses, so
    customised expectations propagate to BOTH gates without
    drift."""
    spec = GhsPopLoader.__loader_spec__  # type: ignore[attr-defined]
    expectations = spec.expectation_set()
    assert GhsPopLoader._expected_source_crs() == expectations.expected_source_crs
    assert (
        GhsPopLoader._expected_min_total_population()
        == expectations.expected_min_total_population
    )


# ---- M7 review-round-3 regressions -------------------------------


@pytest.mark.unit
def test_standardize_raster_rejects_heterogeneous_crs_tile_set(
    tmp_path: Path,
) -> None:
    """Regression (M7 review round 3 #2): rasterio.merge.merge
    silently warps tiles whose CRS differs from the first source's
    CRS, producing plausible-but-misaligned output. The loader now
    detects heterogeneous-CRS tile sets BEFORE merging and raises
    ExpectationSuiteFailed with error_code='crs_mismatch'."""
    from ghsci.storage.errors import ExpectationSuiteFailed

    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir()
    _make_synthetic_raster(
        tiles_dir / "left.tif",
        pixels=np.array([[1, 2], [3, 4]], dtype="float32"),
        origin=(0.0, 2.0),
        pixel_size=1.0,
        crs="EPSG:4326",
    )
    # Stray tile in a DIFFERENT CRS — would silently warp under
    # rio_merge without the gate.
    _make_synthetic_raster(
        tiles_dir / "right.tif",
        pixels=np.array([[5, 6], [7, 8]], dtype="float32"),
        origin=(500_000.0, 4_500_002.0),
        pixel_size=1.0,
        crs="EPSG:32633",
    )

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(tiles_dir)
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    with pytest.raises(ExpectationSuiteFailed) as excinfo:
        loader.standardize(ctx, raw)
    assert excinfo.value.context["error_code"] == "crs_mismatch"
    assert "per_tile_crs" in excinfo.value.context
    assert set(excinfo.value.context["per_tile_crs"]) == {"left.tif", "right.tif"}


@pytest.mark.unit
def test_expected_source_crs_wraps_misconfigured_expectation_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Regression (M7 review round 3 #1): a failure inside
    ``expectation_set()`` (e.g. a misconfigured Pydantic field
    that raises ``ValidationError``) used to propagate as an
    opaque traceback. Now it's wrapped in
    ``ExpectationSuiteFailed`` with
    ``error_code='loader_specific'`` so the runner produces a
    structured failed run."""
    from ghsci.loaders.builtins import population as pop_module
    from ghsci.storage.errors import ExpectationSuiteFailed

    class _BrokenSpec:
        def expectation_set(self) -> object:
            raise ValueError("simulated misconfigured expectation set")

    monkeypatch.setattr(
        pop_module.GhsPopLoader,
        "__loader_spec__",
        _BrokenSpec(),
    )

    src_tif = tmp_path / "src.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.ones((2, 2), dtype="float32"),
        crs="EPSG:4326",
    )
    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.raw_dir.mkdir()
    loader = pop_module.GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    with pytest.raises(ExpectationSuiteFailed) as excinfo:
        loader.standardize(ctx, raw)
    assert excinfo.value.context["error_code"] == "loader_specific"
    assert excinfo.value.context["site"] == "_expected_source_crs"


@pytest.mark.unit
def test_standardize_raster_rejects_crs_less_tile_set(tmp_path: Path) -> None:
    """Regression (M7 review round 5 #B1): a tile set with no CRS
    metadata at all (every tile's ``ds.crs`` is None) used to
    silently pass the heterogeneous-CRS gate because
    ``_crs_equals(None, None)`` returns True. The gate now
    rejects up-front."""
    from ghsci.storage.errors import ExpectationSuiteFailed

    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir()
    # Write GeoTIFFs WITHOUT CRS metadata.
    for name, origin_x in (("left.tif", 0.0), ("right.tif", 2.0)):
        path = tiles_dir / name
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            height=2,
            width=2,
            count=1,
            dtype="float32",
            transform=from_origin(origin_x, 2.0, 1.0, 1.0),
            # crs deliberately omitted
        ) as dst:
            dst.write(np.ones((2, 2), dtype="float32"), 1)

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(tiles_dir)
    ctx.raw_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    with pytest.raises(ExpectationSuiteFailed) as excinfo:
        loader.standardize(ctx, raw)
    assert excinfo.value.context["error_code"] == "crs_mismatch"
    assert excinfo.value.context["reference_tile"] == "left.tif"
    assert "no CRS metadata" in str(excinfo.value)


@pytest.mark.unit
def test_crs_equals_handles_esri_authority_string() -> None:
    """Pin the pyproj API contract that ``ESRI:54009`` (Mollweide,
    the GHS-POP product CRS) parses cleanly. M7 review round 6
    flagged this as a fallback-path concern under stripped pyproj
    installations; we pin pyproj>=3.7.2 so the path works, but
    test it explicitly so a future requirements bump catches the
    regression here rather than at production CRS-gate time."""
    from ghsci.loaders.builtins.population import _crs_equals

    assert _crs_equals("ESRI:54009", "ESRI:54009") is True
    assert _crs_equals("EPSG:4326", "ESRI:54009") is False
    assert _crs_equals("ESRI:54009", "esri:54009") is True


@pytest.mark.unit
def test_fetch_raw_reads_each_tile_once_for_multi_gb_perf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (M7 review round 6 #B1): fetch_raw used to call
    _hash_tile_set (one full read per tile) AND re-hash inline for
    the inventory (a second full read per tile) AND the runner
    invokes source_fingerprint beforehand (a third). On multi-GB
    GHS-POP tile sets that's 3× the necessary I/O.

    Now fetch_raw streams each tile through the hasher and the
    staging-file writer in one pass; the set sha is composed from
    the per-tile shas without re-reading. Test pins by counting
    Path.read_bytes calls on tile files: must be 0 (we use chunked
    reads) and the count of open() calls in 'rb' mode must be 1
    per tile. Track open() since read_bytes isn't used."""
    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir()
    for i in range(3):
        _make_synthetic_raster(
            tiles_dir / f"t{i}.tif",
            pixels=np.full((4, 4), float(i + 1), dtype="float32"),
            origin=(float(i * 4), 4.0),
            pixel_size=1.0,
        )

    # Spy on Path.open via monkeypatch.
    open_counts: dict[str, int] = {}
    real_open = Path.open
    src_parent = str(tiles_dir)

    def _spy_open(self, mode="r", *args, **kwargs):  # type: ignore[no-untyped-def]
        # Only count READS of the SOURCE tile-directory tiles.
        # Destination opens (writes to staged copies under raw_dir)
        # don't count.
        if (
            "r" in str(mode)
            and "b" in str(mode)
            and str(self.parent) == src_parent
            and self.suffix in (".tif", ".tiff")
        ):
            open_counts[self.name] = open_counts.get(self.name, 0) + 1
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _spy_open)

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(tiles_dir)
    ctx.raw_dir.mkdir()
    GhsPopLoader().fetch_raw(ctx)

    # Each tile opened exactly once in 'rb' for the
    # hash-and-stream pass.
    assert open_counts == {
        "t0.tif": 1,
        "t1.tif": 1,
        "t2.tif": 1,
    }, f"fetch_raw read tiles more than once: {open_counts}"


@pytest.mark.unit
def test_fetch_raw_uses_per_run_staging_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (M7 review round 7 #2): the staging directory
    name MUST include the ingestion_run_id so two concurrent
    applies on the same project don't clobber each other's
    partial writes. Pre-fix the hardcoded ``.staging_tmp`` name
    was a per-project shared scratch space.

    Drive: call fetch_raw twice with different ctx.ingestion_run_id
    values; assert both invocations use distinct staging dir names
    that encode the ingestion_run_id."""
    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir()
    _make_synthetic_raster(
        tiles_dir / "t.tif",
        pixels=np.ones((2, 2), dtype="float32"),
    )

    seen_temp_dirs: list[Path] = []
    real_rename = Path.rename

    def _spy_rename(self, target):  # type: ignore[no-untyped-def]
        if ".staging_tmp_" in str(self):
            seen_temp_dirs.append(self)
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", _spy_rename)

    ctx_a = _make_ctx(tmp_path / "a")
    ctx_a.params["source_path"] = str(tiles_dir)
    ctx_a.raw_dir.mkdir(parents=True)
    ctx_b = _make_ctx(tmp_path / "b")
    ctx_b.params["source_path"] = str(tiles_dir)
    ctx_b.raw_dir.mkdir(parents=True)

    GhsPopLoader().fetch_raw(ctx_a)
    GhsPopLoader().fetch_raw(ctx_b)

    assert len(seen_temp_dirs) == 2
    # Different per-run staging dir names → no collision surface.
    assert seen_temp_dirs[0].name != seen_temp_dirs[1].name
    # Per-run name encodes the ingestion_run_id.
    assert str(ctx_a.ingestion_run_id) in seen_temp_dirs[0].name
    assert str(ctx_b.ingestion_run_id) in seen_temp_dirs[1].name


@pytest.mark.unit
def test_fetch_raw_partial_tile_on_write_failure_is_cleaned_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (M7 review round 7 #3): a mid-stream write
    failure (e.g. ENOSPC) used to leave a partially-staged tile
    in the staging directory; the next run would silently
    include it. The fix wraps the staging loop in a try/finally
    that rmtree's the staging dir on exception."""
    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir()
    _make_synthetic_raster(
        tiles_dir / "t.tif",
        pixels=np.ones((2, 2), dtype="float32"),
    )

    # Patch Path.open's write descriptor to fail on first write call.
    real_open = Path.open
    raised = {"yet": False}

    def _flaky_open(self, mode="r", *args, **kwargs):  # type: ignore[no-untyped-def]
        fp = real_open(self, mode, *args, **kwargs)
        if "w" in str(mode) and not raised["yet"] and self.suffix == ".tif":
            raised["yet"] = True

            class _FailingWriter:
                def __init__(self, inner: object) -> None:
                    self._inner = inner

                def __enter__(self) -> object:
                    return self

                def __exit__(self, *exc) -> None:
                    self._inner.close()

                def write(self, _data) -> None:
                    raise OSError(28, "simulated ENOSPC")

            fp.close()
            return _FailingWriter(real_open(self, mode))
        return fp

    monkeypatch.setattr(Path, "open", _flaky_open)

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(tiles_dir)
    ctx.raw_dir.mkdir()

    with pytest.raises(OSError, match="simulated ENOSPC"):
        GhsPopLoader().fetch_raw(ctx)

    # The per-run staging dir was torn down — no partial residue.
    staging_dirs = [
        p for p in ctx.raw_dir.iterdir() if p.name.startswith(".staging_tmp_")
    ]
    assert staging_dirs == [], (
        f"staging directory leaked after mid-stream failure: {staging_dirs}"
    )


@pytest.mark.unit
def test_fetch_raw_landing_dir_collision_handled_by_rename_check(
    tmp_path: Path,
) -> None:
    """Regression (M7 review round 8): if ``landing_dir`` already
    exists when ``fetch_raw`` reaches the placement step, the
    code MUST NOT silently misdirect the move INSIDE the existing
    target (the surprising shutil.move behavior). Pre-fix
    ``shutil.move(staging, existing_landing_dir)`` would create
    ``existing_landing_dir/staging_basename/`` instead of
    failing or short-circuiting.

    Drive: pre-create a landing_dir with the SAME sha-prefix the
    upcoming fetch will compute; assert the staging copies are
    discarded (not nested) and RawAsset.path points at the
    pre-existing landing."""
    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir()
    _make_synthetic_raster(
        tiles_dir / "t.tif",
        pixels=np.ones((2, 2), dtype="float32"),
    )

    # First fetch establishes the landing dir.
    ctx_a = _make_ctx(tmp_path / "a")
    ctx_a.params["source_path"] = str(tiles_dir)
    ctx_a.raw_dir.mkdir(parents=True)
    raw_a = GhsPopLoader().fetch_raw(ctx_a)
    landing_a = raw_a.path
    assert landing_a.exists()

    # Second fetch with same source content (same sha) under the
    # SAME raw_dir. The landing dir already exists from fetch_a.
    ctx_b = _make_ctx(tmp_path / "a")  # same raw_dir base
    ctx_b.params["source_path"] = str(tiles_dir)
    raw_b = GhsPopLoader().fetch_raw(ctx_b)
    # Both fetches landed at the same content-addressed path.
    assert raw_b.path == landing_a
    # No nested ``staging_tmp_xxx`` subdirectory under landing_a.
    nested = list(landing_a.glob(".staging_tmp_*"))
    assert nested == [], f"staging dir nested under landing: {nested}"
    # No leftover staging dir at top level either.
    leftover = list(ctx_b.raw_dir.glob(".staging_tmp_*"))
    assert leftover == [], f"staging dir leaked: {leftover}"


@pytest.mark.unit
def test_fetch_raw_uses_path_rename_not_shutil_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (M7 review round 8): staging and landing dirs
    are both children of ``raw_dir`` — same filesystem — so
    ``Path.rename`` is safe (atomic) and ``shutil.move`` is the
    wrong primitive (it silently misdirects the move INSIDE an
    existing target dir).

    Drive: spy on Path.rename to assert it's used for the
    staging→landing placement."""
    tiles_dir = tmp_path / "tiles"
    tiles_dir.mkdir()
    _make_synthetic_raster(
        tiles_dir / "t.tif",
        pixels=np.ones((2, 2), dtype="float32"),
    )

    rename_calls: list[tuple[str, str]] = []
    real_rename = Path.rename

    def _spy_rename(self, target):  # type: ignore[no-untyped-def]
        rename_calls.append((str(self), str(target)))
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", _spy_rename)

    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(tiles_dir)
    ctx.raw_dir.mkdir()
    GhsPopLoader().fetch_raw(ctx)

    staging_renames = [(s, t) for s, t in rename_calls if ".staging_tmp_" in s]
    assert len(staging_renames) == 1, (
        f"expected one Path.rename for staging→landing; got {rename_calls}"
    )


@pytest.mark.unit
def test_to_curated_raster_centroid_sample_picks_pixel_at_each_cell_center(
    tmp_path: Path,
) -> None:
    """``aggregation_method='centroid_sample'`` reads the raster value
    at each cell's centroid (legacy v0 method).

    Pixel layout (origin top-left, pixel_size=1.0, value = 1..16):
        col=0..3  →  x=[0..1, 1..2, 2..3, 3..4]
        row=0..3  →  y=[3..4, 2..3, 1..2, 0..1]

    Cells are placed inside a single pixel each so the centroid
    unambiguously samples that pixel:
        cell_a (0.0, 3.0, 1.0, 4.0) centroid (0.5, 3.5) → value 1
        cell_b (3.0, 3.0, 4.0, 4.0) centroid (3.5, 3.5) → value 4
        cell_c (0.0, 0.0, 1.0, 1.0) centroid (0.5, 0.5) → value 13
        cell_d (2.0, 1.0, 3.0, 2.0) centroid (2.5, 1.5) → value 11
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
    ctx.params["aggregation_method"] = "centroid_sample"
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
            (0.0, 3.0, 1.0, 4.0),
            record_ref="a",
            feature_type_id=ftype,
            source_id=src_id,
            ingestion_run_id=run_id,
        ),
        _make_cell_feature(
            (3.0, 3.0, 4.0, 4.0),
            record_ref="b",
            feature_type_id=ftype,
            source_id=src_id,
            ingestion_run_id=run_id,
        ),
        _make_cell_feature(
            (0.0, 0.0, 1.0, 1.0),
            record_ref="c",
            feature_type_id=ftype,
            source_id=src_id,
            ingestion_run_id=run_id,
        ),
        _make_cell_feature(
            (2.0, 1.0, 3.0, 2.0),
            record_ref="d",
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
        next(c.source_record_ref for c in cells if c.id == obs.feature_id): (
            obs.value_numeric
        )
        for obs in batch.observations
    }
    assert by_cell == {"a": 1.0, "b": 4.0, "c": 13.0, "d": 11.0}
    assert all(
        obs.lineage_json["stats_method"] == "rasterio:centroid_sample"
        for obs in batch.observations
    )


@pytest.mark.unit
def test_to_curated_raster_centroid_sample_skips_nodata_cells(
    tmp_path: Path,
) -> None:
    """Cells whose centroid lands on a nodata or negative-sentinel
    pixel produce NO observation row (matching the exactextract path's
    all-nodata semantics)."""
    src_tif = tmp_path / "pop.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array(
            [
                [10.0, -200.0, 12.0, 13.0],
                [14.0, 15.0, 16.0, 17.0],
                [18.0, 19.0, 20.0, 21.0],
                [22.0, 23.0, 24.0, 25.0],
            ],
            dtype="float32",
        ),
        nodata=-200.0,
    )
    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.params["aggregation_method"] = "centroid_sample"
    ctx.raw_dir.mkdir()
    ctx.standardized_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    ftype = FeatureTypeId(uuid4())
    cells = [
        # Centroid (0.5, 3.5) → pixel(0,0) = 10.0 (valid)
        _make_cell_feature(
            (0.0, 3.0, 1.0, 4.0),
            record_ref="valid",
            feature_type_id=ftype,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
        ),
        # Centroid (1.5, 3.5) → pixel(1,0) = -200 (nodata) — skipped
        _make_cell_feature(
            (1.0, 3.0, 2.0, 4.0),
            record_ref="nodata",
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
    record_refs = {
        next(c.source_record_ref for c in cells if c.id == obs.feature_id)
        for obs in batch.observations
    }
    assert record_refs == {"valid"}


@pytest.mark.unit
def test_attribute_key_custom_value_lands_on_observations(
    tmp_path: Path,
) -> None:
    """A custom ``attribute_key`` flows through to every emitted
    observation row. Catches: a regression where the loader hard-
    codes ``"population_total"`` regardless of the param."""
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
    ctx.params["attribute_key"] = "population_2030_projection"
    ctx.params["unit"] = "people_projected"
    ctx.raw_dir.mkdir()
    ctx.standardized_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)
    cells = [
        _make_cell_feature(
            (0.0, 3.0, 1.0, 4.0),
            record_ref="x",
            feature_type_id=FeatureTypeId(uuid4()),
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
    assert len(batch.observations) == 1
    obs = batch.observations[0]
    assert obs.attribute_key == "population_2030_projection"
    assert obs.unit == "people_projected"


@pytest.mark.unit
def test_min_value_threshold_filter_drops_low_value_cells_exactextract(
    tmp_path: Path,
) -> None:
    """``min_value_threshold`` drops cells whose aggregated value
    falls below the threshold (legacy pop_min_threshold). Tested
    against the exactextract path."""
    src_tif = tmp_path / "pop.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array(
            [
                [10.0, 0.5, 0.0, 100.0],
                [10.0, 0.5, 0.0, 100.0],
                [10.0, 0.5, 0.0, 100.0],
                [10.0, 0.5, 0.0, 100.0],
            ],
            dtype="float32",
        ),
    )
    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.params["min_value_threshold"] = 1.0  # legacy pop_min_threshold
    ctx.raw_dir.mkdir()
    ctx.standardized_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    ftype = FeatureTypeId(uuid4())
    src_id = ctx.source_id
    run_id = ctx.ingestion_run_id

    # 4 cells, each 1×4 covering one column → each cell sums one column.
    # column 0 (values 10): sum=40 ≥ 1 → kept
    # column 1 (values 0.5): sum=2.0 ≥ 1 → kept
    # column 2 (values 0): sum=0 < 1 → DROPPED
    # column 3 (values 100): sum=400 ≥ 1 → kept
    cells = [
        _make_cell_feature(
            (col, 0.0, col + 1.0, 4.0),
            record_ref=f"col{col}",
            feature_type_id=ftype,
            source_id=src_id,
            ingestion_run_id=run_id,
        )
        for col in (0, 1, 2, 3)
    ]
    grid_result = LoaderRunResult(
        loader_cls=GhsPopLoader,
        spec=GhsPopLoader.__loader_spec__,  # type: ignore[attr-defined]
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": cells, "observations": [], "relationships": []},
    )
    batch = loader.to_curated(ctx, std, {"grid_cells": grid_result})

    record_refs = {
        next(c.source_record_ref for c in cells if c.id == obs.feature_id)
        for obs in batch.observations
    }
    # col0, col1 sum (40, 2) ≥ 1 — kept; col2 (0) below threshold — dropped;
    # col3 (400) — kept.
    assert record_refs == {"col0", "col1", "col3"}


@pytest.mark.unit
def test_min_value_threshold_filter_drops_low_value_cells_centroid(
    tmp_path: Path,
) -> None:
    """Same threshold filter applied via the centroid-sample path
    (legacy aggregation method). Single-pixel cells make the rounded
    value equal to the raw pixel."""
    src_tif = tmp_path / "pop.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array(
            [[10.0, 0.4, 0.0, 100.0]],  # 1×4 raster → cells sample one pixel each
            dtype="float32",
        ),
    )
    ctx = _make_ctx(tmp_path)
    ctx.params["source_path"] = str(src_tif)
    ctx.params["aggregation_method"] = "centroid_sample"
    ctx.params["min_value_threshold"] = 1.0
    ctx.raw_dir.mkdir()
    ctx.standardized_dir.mkdir()
    loader = GhsPopLoader()
    raw = loader.fetch_raw(ctx)
    std = loader.standardize(ctx, raw)

    ftype = FeatureTypeId(uuid4())
    # Default raster origin=(0,4), pixel_size=1 → 1×4 raster covers
    # y∈[3,4], x∈[0,4]. Cells must lie in that y range so their
    # centroids land on the intended pixels.
    cells = [
        _make_cell_feature(
            (col, 3.0, col + 1.0, 4.0),
            record_ref=f"col{col}",
            feature_type_id=ftype,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
        )
        for col in (0, 1, 2, 3)
    ]
    grid_result = LoaderRunResult(
        loader_cls=GhsPopLoader,
        spec=GhsPopLoader.__loader_spec__,  # type: ignore[attr-defined]
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": cells, "observations": [], "relationships": []},
    )
    batch = loader.to_curated(ctx, std, {"grid_cells": grid_result})

    record_refs = {
        next(c.source_record_ref for c in cells if c.id == obs.feature_id)
        for obs in batch.observations
    }
    # round(10.0)=10 ≥ 1, round(0.4)=0 < 1 (dropped), round(0.0)=0 < 1 (dropped),
    # round(100.0)=100 ≥ 1.
    assert record_refs == {"col0", "col3"}
