"""Tier 2 — RasterGridLoader: general-purpose raster → grid_cell features.

Validates the modern raster-native pattern (cells = pixels) with
synthetic 4×4 raster fixtures. Same scaffolding shape as the
GhsPopLoader tests so regressions surface quickly.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import rasterio
import shapely.wkb
from pydantic import ValidationError
from rasterio.transform import from_origin
from shapely.geometry import box

from ghsci.loaders.builtins.raster_grid import (
    RasterGridLoader,
    RasterGridLoaderParams,
)
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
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
    transform = from_origin(origin[0], origin[1], pixel_size, pixel_size)
    profile: dict[str, Any] = {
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


def _make_region_upstream(polygon: Any) -> LoaderRunResult:
    from ghsci.loaders.decorator import LoaderSpec

    feat = FeatureRow(
        id=uuid4(),
        feature_type_id=FeatureTypeId(uuid4()),
        type_slug="region",
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=shapely.wkb.dumps(polygon).hex().upper(),
        name=None,
        source_record_ref="project_region",
        attributes_json={},
        valid_from=datetime.now(UTC),
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )
    return LoaderRunResult(
        loader_cls=type("FakeRegion", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="region",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=feat.ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [feat]},
    )


def _make_ctx(params_dict: dict[str, Any], tmp_path: Path) -> LoaderContext:
    return LoaderContext(
        project_id=ProjectId(uuid4()),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=IngestionRunId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        scenario_id=None,
        raw_dir=tmp_path / "raw",
        standardized_dir=tmp_path / "std",
        work_dir=tmp_path / "work",
        artifact_dir=tmp_path / "art",
        params=params_dict,
        started_at=datetime.now(UTC),
    )


# ---- params validation -------------------------------------------


@pytest.mark.unit
def test_params_band_must_be_positive() -> None:
    with pytest.raises(ValidationError, match="band must be"):
        RasterGridLoaderParams(
            source_path="/x.tif", feature_type_id=str(uuid4()), band=0
        )


@pytest.mark.unit
def test_params_min_intersection_pct_range() -> None:
    with pytest.raises(ValidationError, match="min_intersection_pct"):
        RasterGridLoaderParams(
            source_path="/x.tif",
            feature_type_id=str(uuid4()),
            min_intersection_pct=1.5,
        )


@pytest.mark.unit
def test_params_centroid_mode_rejects_min_intersection() -> None:
    """Centroid inclusion is binary — min_intersection_pct is meaningless."""
    with pytest.raises(ValidationError, match="centroid"):
        RasterGridLoaderParams(
            source_path="/x.tif",
            feature_type_id=str(uuid4()),
            pixel_inclusion="centroid",
            min_intersection_pct=0.5,
        )


# ---- derive happy path -------------------------------------------


@pytest.mark.unit
def test_derive_emits_one_cell_one_obs_per_pixel(tmp_path: Path) -> None:
    """4×4 raster of values 1..16, region covers all pixels — emit
    16 cells + 16 observations + 16 containment edges."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array(
            [[1, 2, 3, 4], [5, 6, 7, 8], [9, 10, 11, 12], [13, 14, 15, 16]],
            dtype="float32",
        ),
    )
    region_polygon = box(0.0, 0.0, 4.0, 4.0)  # covers entire raster
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(region_polygon)}
    )
    assert len(batch.features) == 16
    assert len(batch.observations) == 16
    assert len(batch.relationships) == 16

    by_value = sorted(o.value_numeric for o in batch.observations)
    assert by_value == list(range(1, 17))
    # Every observation carries the configured attribute_key + unit.
    assert all(o.attribute_key == "population_total" for o in batch.observations)
    assert all(o.unit == "people" for o in batch.observations)


@pytest.mark.unit
def test_derive_pixel_geometry_is_in_4326(tmp_path: Path) -> None:
    """Cells are stored in EPSG:4326 even when raster is in another CRS."""
    src_tif = tmp_path / "ras.tif"
    # Synthetic raster in EPSG:3857; same numbers.
    _make_synthetic_raster(
        src_tif,
        pixels=np.array([[10.0]], dtype="float32"),
        origin=(0.0, 1000.0),
        pixel_size=1000.0,
        crs="EPSG:3857",
    )
    # Region covers a tiny area near origin (in 4326). The pixel
    # extends ~9° at the equator (1000 m × m → degrees roughly).
    region_polygon = box(-1.0, -1.0, 1.0, 1.0)
    p = RasterGridLoaderParams(source_path=str(src_tif), feature_type_id=str(uuid4()))
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(region_polygon)}
    )
    assert len(batch.features) >= 1
    geom = shapely.wkb.loads(bytes.fromhex(batch.features[0].geometry_wkb_hex))
    minx, miny, maxx, maxy = geom.bounds
    # 1000 m at the equator ≈ 0.009°. Reprojected pixel geometry
    # should lie in degree-scale ranges, not metre-scale.
    assert -2.0 < minx < 2.0 and -2.0 < maxx < 2.0
    assert -2.0 < miny < 2.0 and -2.0 < maxy < 2.0


# ---- nodata handling ---------------------------------------------


@pytest.mark.unit
def test_derive_skips_nodata_pixels(tmp_path: Path) -> None:
    """Pixels equal to the raster's nodata value emit nothing."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array(
            [[10.0, -200.0, 12.0, 13.0], [14.0, 15.0, 16.0, 17.0]],
            dtype="float32",
        ),
        nodata=-200.0,
    )
    region_polygon = box(0.0, 2.0, 4.0, 4.0)
    p = RasterGridLoaderParams(source_path=str(src_tif), feature_type_id=str(uuid4()))
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(region_polygon)}
    )
    # 8 pixels in the raster, 1 is nodata → 7 cells.
    assert len(batch.features) == 7
    assert -200.0 not in {o.value_numeric for o in batch.observations}


# ---- region-clip behaviour ---------------------------------------


@pytest.mark.unit
def test_derive_clips_to_region_polygon(tmp_path: Path) -> None:
    """Region covers only part of the raster — only intersecting
    pixels are emitted."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array(
            [[1, 2, 3, 4], [5, 6, 7, 8], [9, 10, 11, 12], [13, 14, 15, 16]],
            dtype="float32",
        ),
    )
    # Region = top-left quadrant of raster (covers pixels 1, 2, 5, 6).
    region_polygon = box(0.0, 2.0, 2.0, 4.0)
    p = RasterGridLoaderParams(source_path=str(src_tif), feature_type_id=str(uuid4()))
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(region_polygon)}
    )
    by_value = sorted(o.value_numeric for o in batch.observations)
    assert by_value == [1.0, 2.0, 5.0, 6.0]


# ---- min_intersection_pct ----------------------------------------


@pytest.mark.unit
def test_min_intersection_pct_drops_boundary_pixels(tmp_path: Path) -> None:
    """A region partially covering some pixels — min_intersection_pct
    drops pixels with low overlap."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array([[1, 2, 3, 4]], dtype="float32"),
    )
    # Region barely overlaps pixel 0 (10%) and fully covers pixels 1-3.
    # Pixel 0 covers x∈[0,1], the region covers x∈[0.9, 4]
    region_polygon = box(0.9, 3.0, 4.0, 4.0)
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        min_intersection_pct=0.5,
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(region_polygon)}
    )
    by_value = sorted(o.value_numeric for o in batch.observations)
    # pixel 0 (10% overlap) dropped; pixels 1-3 kept.
    assert by_value == [2.0, 3.0, 4.0]


@pytest.mark.unit
def test_area_intersection_pct_attribute_always_emitted(tmp_path: Path) -> None:
    """Every cell carries its area_intersection_pct regardless of
    whether the filter is active."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(src_tif, pixels=np.array([[10.0]], dtype="float32"))
    region_polygon = box(0.0, 3.0, 1.0, 4.0)  # covers whole pixel
    p = RasterGridLoaderParams(source_path=str(src_tif), feature_type_id=str(uuid4()))
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(region_polygon)}
    )
    [feat] = batch.features
    assert feat.attributes_json["area_intersection_pct"] == 1.0
    assert feat.attributes_json["row"] == 0
    assert feat.attributes_json["col"] == 0


# ---- pixel_inclusion="centroid" ----------------------------------


@pytest.mark.unit
def test_pixel_inclusion_centroid_excludes_partial_pixels(tmp_path: Path) -> None:
    """Centroid mode: pixel emitted only if its centroid is inside
    the region polygon."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array([[1, 2, 3, 4]], dtype="float32"),
    )
    # Region's east edge cuts through pixel 2 (centroid at x=2.5):
    # if region ends at x=2.4 the centroid is OUTSIDE the region,
    # so pixel 2 is dropped. Pixels 0, 1 (centroids at 0.5, 1.5) are
    # inside.
    region_polygon = box(0.0, 3.0, 2.4, 4.0)
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        pixel_inclusion="centroid",
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(region_polygon)}
    )
    by_value = sorted(o.value_numeric for o in batch.observations)
    assert by_value == [1.0, 2.0]
