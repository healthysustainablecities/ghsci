"""Tier 2 — RasterGridLoader: general-purpose raster → grid_cell features.

Validates the modern raster-native pattern (cells = pixels) with
synthetic 4×4 raster fixtures. Same scaffolding shape as the
GhsPopLoader tests so regressions surface quickly.
"""

from __future__ import annotations

import math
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
from ghsci.loaders.columnar import ColumnarCuratedBatch
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.roi._geometry import geodesic_area_km2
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
    return _make_region_upstream_with_refs({"project_region": polygon})[0]


def _make_region_upstream_with_refs(
    polygons_by_ref: dict[str, Any],
) -> tuple[LoaderRunResult, dict[str, FeatureRow]]:
    from ghsci.loaders.decorator import LoaderSpec

    features = {
        ref: FeatureRow(
            id=uuid4(),
            feature_type_id=FeatureTypeId(uuid4()),
            type_slug="region",
            source_id=DataSourceId(uuid4()),
            ingestion_run_id=IngestionRunId(uuid4()),
            geometry_wkb_hex=shapely.wkb.dumps(polygon).hex().upper(),
            name=None,
            source_record_ref=ref,
            attributes_json={},
            valid_from=datetime.now(UTC),
            valid_to=None,
            is_current=True,
            created_at=datetime.now(UTC),
        )
        for ref, polygon in polygons_by_ref.items()
    }
    result = LoaderRunResult(
        loader_cls=type("FakeRegion", (), {}),
        spec=LoaderSpec(
            provider="derived",
            integration_role="region",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=next(iter(features.values())).ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": list(features.values())},
    )
    return result, features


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
def test_stac_metadata_is_not_silently_ignored_by_legacy_modes() -> None:
    with pytest.raises(ValidationError, match="validated and persisted only"):
        RasterGridLoaderParams(
            source_path="/x.tif",
            feature_type_id=str(uuid4()),
            stac_metadata={},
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
    # The 1 km pixel spans ~0.009° east/north of the origin; the region sits inside it
    # (a region past the raster is refused: the grid would be a short count).
    region_polygon = box(0.001, 0.001, 0.008, 0.008)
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
def _nodata_batch(tmp_path: Path, policy: str) -> Any:
    """One nodata pixel sitting squarely inside the analysis region."""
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
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        nodata_policy=policy,  # type: ignore[arg-type]
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    return RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(region_polygon)}
    )


@pytest.mark.unit
def test_nodata_policy_error_is_the_default_and_refuses_to_guess(
    tmp_path: Path,
) -> None:
    """NoData means different things in different products — ocean in one, a hole in
    the data in another — so the loader will not guess. The default makes the operator
    say which, rather than inheriting someone else's assumption."""
    p = RasterGridLoaderParams(source_path="/x.tif", feature_type_id=str(uuid4()))
    assert p.nodata_policy == "error"
    with pytest.raises(ValueError, match="nodata_policy"):
        _nodata_batch(tmp_path, "error")


@pytest.mark.unit
def test_nodata_policy_zero_emits_the_cell_with_zero_population(
    tmp_path: Path,
) -> None:
    """ "Zero" must still emit the cell.

    Dropping it is NOT equivalent to a zero-population cell: a dropped cell also
    vanishes from the choropleth, from the region's containment descendants, and from
    the grid-grain density results. Only its *population* is zero."""
    batch = _nodata_batch(tmp_path, "zero")
    assert len(batch.features) == 8  # all 8 pixels, including the nodata one
    assert len(batch.relationships) == 8
    by_ref = {o.feature_id: o for o in batch.observations}
    nodata_cell = next(f for f in batch.features if f.source_record_ref == "px_0_1")
    assert by_ref[nodata_cell.id].value_numeric == 0.0
    assert by_ref[nodata_cell.id].quality_flag == "ok"
    assert -200.0 not in {o.value_numeric for o in batch.observations}


@pytest.mark.unit
def test_nodata_policy_missing_emits_the_cell_with_a_null_observation(
    tmp_path: Path,
) -> None:
    """ "Missing" records the cell as unknown rather than inventing a zero, so the
    regional aggregate refuses to compute instead of quietly understating itself."""
    batch = _nodata_batch(tmp_path, "missing")
    assert len(batch.features) == 8
    nodata_cell = next(f for f in batch.features if f.source_record_ref == "px_0_1")
    obs = next(o for o in batch.observations if o.feature_id == nodata_cell.id)
    assert obs.value_numeric is None
    assert obs.quality_flag == "null"


@pytest.mark.unit
def test_nodata_outside_the_analysis_region_is_never_an_error(tmp_path: Path) -> None:
    """The ocean around a coastal city is nodata in the buffer, and that is fine — a
    cell with no analysis-region overlap contributes nothing analytically, so its
    missing data is nobody's problem. Without this, ``nodata_policy="error"`` would be
    unusable for every island and every coastline."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array([[10.0, -200.0, -200.0, -200.0]], dtype="float32"),
        nodata=-200.0,
    )
    region_result, _ = _make_region_upstream_with_refs(
        {
            "project_region": box(0.0, 3.0, 1.0, 4.0),  # only pixel 0
            "project_region_buffered": box(0.0, 3.0, 4.0, 4.0),  # all four
        }
    )
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        region_record_ref="project_region_buffered",
        analysis_region_record_ref="project_region",
        nodata_policy="error",
    )
    batch = RasterGridLoader().derive(
        _make_ctx(p.model_dump(), tmp_path), {"region": region_result}
    )
    # Only the one real pixel survives; the three nodata buffer pixels are skipped
    # without complaint.
    assert [f.source_record_ref for f in batch.features] == ["px_0_0"]
    assert len(batch.relationships) == 1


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


@pytest.mark.unit
def test_buffered_grid_emits_all_cells_but_relationships_only_analysis_region(
    tmp_path: Path,
) -> None:
    """Buffered population/grid cells are visible in Explore, while the
    analysis-region relationship chain still scopes Results."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array([[1, 2, 3, 4]], dtype="float32"),
    )
    region_result, regions = _make_region_upstream_with_refs(
        {
            "project_region": box(0.0, 3.0, 2.0, 4.0),
            "project_region_buffered": box(0.0, 3.0, 4.0, 4.0),
        }
    )
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        region_record_ref="project_region_buffered",
        analysis_region_record_ref="project_region",
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(ctx, {"region": region_result})

    assert sorted(o.value_numeric for o in batch.observations) == [1.0, 2.0, 3.0, 4.0]
    assert len(batch.features) == 4
    assert len(batch.relationships) == 2
    assert {r.parent_feature_id for r in batch.relationships} == {
        regions["project_region"].id
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    ("region_right_x", "expected_fraction"),
    [
        (1.00, 0.00),  # pixel 1 exactly on the boundary: no overlap, no edge
        (1.05, 0.05),
        (1.099, 0.099),  # just under the old 10% cliff
        (1.101, 0.101),  # just over it
        (1.20, 0.20),
        (2.00, 1.00),  # fully inside
    ],
)
def test_boundary_cells_are_weighted_by_coverage_not_thresholded(
    tmp_path: Path, region_right_x: float, expected_fraction: float
) -> None:
    """The 10% rule is gone, and nothing replaces it: a boundary cell contributes in
    proportion to how much of it lies inside the analysis region.

    The old rule made a 9.9% cell contribute *nothing* and a 10.1% cell contribute
    *everything* — a whole cell's population turning on a boundary nudge of 0.2%.
    Population is extensive, so what a cell owes the region is its share, and every
    cell with any share at all now carries a containment edge."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(src_tif, pixels=np.array([[1, 2, 3, 4]], dtype="float32"))
    # Pixels span x∈[0,4] (1 unit each), y∈[3,4]. The analysis region covers
    # x∈[0, region_right_x]: pixel 0 is 100% inside; pixel 1's overlap fraction
    # is (region_right_x - 1).
    region_result, _regions = _make_region_upstream_with_refs(
        {
            "project_region": box(0.0, 3.0, region_right_x, 4.0),
            "project_region_buffered": box(0.0, 3.0, 4.0, 4.0),
        }
    )
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        region_record_ref="project_region_buffered",
        analysis_region_record_ref="project_region",
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(ctx, {"region": region_result})

    assert len(batch.features) == 4  # all buffered cells emitted, as before
    by_ref = {f.source_record_ref: f for f in batch.features}
    fraction = by_ref["px_0_1"].attributes_json["analysis_region_overlap_fraction"]
    # Not *exactly* the longitude ratio, and that is the geodesy being honest: the
    # north and south edges of a lon/lat box are geodesics, not parallels, so the box's
    # area is not linear in longitude. The residual is ~2e-5 relative. A planar
    # EPSG:4326 area would give a rounder-looking number and a wronger one.
    assert fraction == pytest.approx(expected_fraction, rel=1e-3, abs=1e-9)

    # An edge exists for every cell with *any* overlap — membership is no longer a
    # threshold, it is "is any of you inside".
    expected_edges = 1 + (1 if expected_fraction > 0 else 0)
    assert len(batch.relationships) == expected_edges

    # And the cell's own population is untouched by where the boundary fell: the
    # apportioning happens when the region aggregates it, not when it is stored.
    obs = {o.feature_id: o.value_numeric for o in batch.observations}
    assert obs[by_ref["px_0_1"].id] == 2.0


@pytest.mark.unit
def test_boundary_weighting_is_continuous_across_the_old_10pct_cliff(
    tmp_path: Path,
) -> None:
    """Sweep the boundary across a cell and the regional population moves smoothly.

    This is the whole point of the change, stated as one assertion: crossing 10%
    changes the region's population by the width of the step, not by a whole cell."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(src_tif, pixels=np.array([[100, 100]], dtype="float32"))

    def regional_population(right_x: float) -> float:
        region_result, _ = _make_region_upstream_with_refs(
            {
                "project_region": box(0.0, 3.0, right_x, 4.0),
                "project_region_buffered": box(0.0, 3.0, 2.0, 4.0),
            }
        )
        p = RasterGridLoaderParams(
            source_path=str(src_tif),
            feature_type_id=str(uuid4()),
            region_record_ref="project_region_buffered",
            analysis_region_record_ref="project_region",
        )
        batch = RasterGridLoader().derive(
            _make_ctx(p.model_dump(), tmp_path), {"region": region_result}
        )
        obs = {o.feature_id: o.value_numeric or 0.0 for o in batch.observations}
        return sum(
            obs[f.id] * f.attributes_json["analysis_region_overlap_fraction"]
            for f in batch.features
        )

    below = regional_population(1.099)
    above = regional_population(1.101)
    # The step across the old cliff is ~0.2 people, not the ~100 the threshold caused.
    assert above - below == pytest.approx(0.2, abs=0.05)
    # ... and the whole sweep is monotone and smooth.
    populations = [regional_population(x) for x in (1.0, 1.05, 1.2, 1.5, 1.9)]
    assert populations == sorted(populations)
    steps = [b - a for a, b in zip(populations[:-1], populations[1:], strict=True)]
    assert max(steps) < 45.0  # no single step approaches a whole cell (100 people)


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
def test_cells_carry_both_overlap_fractions_and_they_are_not_the_same_thing(
    tmp_path: Path,
) -> None:
    """Two fractions, and confusing them is how the boundary bug survived so long.

    ``acquisition_region_overlap_fraction`` measures the cell against the *buffered*
    polygon the raster was vectorised over — with a buffer it is ~1.0 for everything
    and says nothing about the boundary. ``analysis_region_overlap_fraction`` measures
    it against the unbuffered ``project_region``, and that is the one every regional
    population number is weighted by. The old ``area_intersection_pct`` was the
    former, wearing a name that sounded like the latter."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(src_tif, pixels=np.array([[1, 2]], dtype="float32"))
    region_result, _ = _make_region_upstream_with_refs(
        {
            "project_region": box(0.0, 3.0, 1.25, 4.0),  # pixel 1 is 25% inside
            "project_region_buffered": box(0.0, 3.0, 2.0, 4.0),  # both fully inside
        }
    )
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        region_record_ref="project_region_buffered",
        analysis_region_record_ref="project_region",
    )
    batch = RasterGridLoader().derive(
        _make_ctx(p.model_dump(), tmp_path), {"region": region_result}
    )
    boundary = next(f for f in batch.features if f.source_record_ref == "px_0_1")
    assert boundary.attributes_json["acquisition_region_overlap_fraction"] == 1.0
    assert boundary.attributes_json["analysis_region_overlap_fraction"] == (
        pytest.approx(0.25, rel=1e-3)
    )
    assert boundary.attributes_json["row"] == 0
    assert boundary.attributes_json["col"] == 1
    # The ambiguous old name is gone outright — no alias, no dual-read.
    assert "area_intersection_pct" not in boundary.attributes_json


@pytest.mark.unit
def test_stored_geometry_is_the_footprint_its_area_belongs_to(tmp_path: Path) -> None:
    """``geodesic_area_km2(stored_geometry)`` must equal the stored ``area_km2``.

    A pixel is a rectangle in the *raster's* CRS; in EPSG:4326 its edges curve. If the
    loader stored four corners but measured a densified footprint (or vice versa), the
    stored polygon and the stored area would describe slightly different shapes — and
    grid-cell density, which divides one by the other, would be quietly wrong."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(src_tif, pixels=np.array([[10.0]], dtype="float32"))
    p = RasterGridLoaderParams(source_path=str(src_tif), feature_type_id=str(uuid4()))
    batch = RasterGridLoader().derive(
        _make_ctx(p.model_dump(), tmp_path),
        {"region": _make_region_upstream(box(0.0, 3.0, 1.0, 4.0))},
    )
    [feat] = batch.features
    stored = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
    assert geodesic_area_km2(stored) == pytest.approx(
        feat.attributes_json["area_km2"], rel=1e-12
    )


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


# ---- Codex finding #3: window-global pixel IDs -------------------


@pytest.mark.unit
def test_pixel_ids_are_raster_global_not_window_local(tmp_path: Path) -> None:
    """Same physical raster pixel must get the same UUID5 feature_id
    no matter which sub-window of the raster the loader reads.

    Codex M10.6.4 finding #3 regression: previously the loader used
    window-local row/col in source_record_ref, so different region
    windows over the same raster produced DIFFERENT UUIDs for the
    SAME physical pixel — silently corrupting deterministic-replay
    semantics on which scenario lineage relies.
    """
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array(
            [[1, 2, 3, 4], [5, 6, 7, 8], [9, 10, 11, 12], [13, 14, 15, 16]],
            dtype="float32",
        ),
    )

    # Two different region windows — both contain pixel(row=2,col=2)
    # which has value 11.
    region_full = box(0.0, 0.0, 4.0, 4.0)  # whole raster
    region_partial = box(2.0, 1.0, 4.0, 3.0)  # bottom-right quadrant

    # Use the SAME feature_type_id + SAME source_id so deterministic
    # UUID5 generation is identical across runs (only record_ref can
    # vary).
    ftype_id = str(uuid4())
    p_full = RasterGridLoaderParams(source_path=str(src_tif), feature_type_id=ftype_id)
    p_partial = RasterGridLoaderParams(
        source_path=str(src_tif), feature_type_id=ftype_id
    )
    ctx_full = _make_ctx(p_full.model_dump(), tmp_path)
    ctx_partial = _make_ctx(p_partial.model_dump(), tmp_path)
    # Critical: same source_id between runs (otherwise the UUID5
    # input differs for legitimate reasons).
    ctx_partial = LoaderContext(
        project_id=ctx_partial.project_id,
        source_id=ctx_full.source_id,  # ← same source
        ingestion_run_id=ctx_partial.ingestion_run_id,
        config_snapshot_id=ctx_partial.config_snapshot_id,
        scenario_id=None,
        raw_dir=ctx_partial.raw_dir,
        standardized_dir=ctx_partial.standardized_dir,
        work_dir=ctx_partial.work_dir,
        artifact_dir=ctx_partial.artifact_dir,
        params=ctx_partial.params,
        started_at=ctx_partial.started_at,
    )

    batch_full = RasterGridLoader().derive(
        ctx_full, {"region": _make_region_upstream(region_full)}
    )
    batch_partial = RasterGridLoader().derive(
        ctx_partial, {"region": _make_region_upstream(region_partial)}
    )

    # Find pixel value=11 in both batches; their feature_ids MUST match.
    def _find_id_for_value(batch, target_value):
        for cell in batch.features:
            obs = next((o for o in batch.observations if o.feature_id == cell.id), None)
            if obs is not None and obs.value_numeric == target_value:
                return cell.id, cell.source_record_ref, cell.attributes_json
        return None, None, None

    full_id, full_ref, full_attrs = _find_id_for_value(batch_full, 11.0)
    partial_id, partial_ref, partial_attrs = _find_id_for_value(batch_partial, 11.0)

    assert full_id is not None, "value=11 missing from full-raster batch"
    assert partial_id is not None, "value=11 missing from partial-raster batch"

    # The same physical pixel must have the same record_ref AND id
    # AND the same row/col attributes — independent of which sub-
    # window read it.
    assert full_ref == partial_ref, (
        f"record_ref differs between full ({full_ref}) and partial "
        f"({partial_ref}) — pixel IDs are window-local, not raster-global"
    )
    assert full_id == partial_id, (
        "feature_id differs between runs for the same physical pixel; "
        "deterministic-replay broken"
    )
    assert full_attrs["row"] == partial_attrs["row"]
    assert full_attrs["col"] == partial_attrs["col"]


# ---- Codex finding #2: source_fingerprint --------------------------


@pytest.mark.unit
def test_source_fingerprint_changes_when_raster_bytes_change(
    tmp_path: Path,
) -> None:
    """Same source_path, different bytes → distinct fingerprint.
    Catches the regression where re-applies could reuse a stale
    ingestion_run after the raster file is overwritten in place
    (Codex M10.6.4 finding #2)."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(src_tif, pixels=np.array([[1.0, 2.0]], dtype="float32"))
    fp1 = RasterGridLoader.source_fingerprint({"source_path": str(src_tif)})
    # Overwrite with different bytes.
    _make_synthetic_raster(src_tif, pixels=np.array([[10.0, 20.0]], dtype="float32"))
    fp2 = RasterGridLoader.source_fingerprint({"source_path": str(src_tif)})
    assert fp1 != fp2, (
        "fingerprint did not change after raster bytes were rewritten — "
        "deterministic-replay broken; idempotency key would reuse stale run"
    )
    # Same path + same bytes → same fingerprint (re-runs identical).
    fp3 = RasterGridLoader.source_fingerprint({"source_path": str(src_tif)})
    assert fp2 == fp3


@pytest.mark.unit
def test_source_fingerprint_missing_file_raises(tmp_path: Path) -> None:
    """No silent passthrough on a missing source — fail loud."""
    with pytest.raises(FileNotFoundError):
        RasterGridLoader.source_fingerprint(
            {"source_path": str(tmp_path / "absent.tif")}
        )


@pytest.mark.unit
def test_source_fingerprint_missing_param_raises() -> None:
    with pytest.raises(KeyError, match="source_path"):
        RasterGridLoader.source_fingerprint({})


@pytest.mark.unit
def test_source_fingerprint_directory_rejected(tmp_path: Path) -> None:
    """Multi-tile inputs aren't supported (GhsPopLoader's territory).
    Fail loud rather than silently fingerprinting nothing."""
    d = tmp_path / "tiles"
    d.mkdir()
    with pytest.raises(ValueError, match="multi-tile"):
        RasterGridLoader.source_fingerprint({"source_path": str(d)})


# ---- Codex finding #4: validate_as_cog -----------------------------


@pytest.mark.unit
def test_validate_as_cog_default_is_true() -> None:
    """Default-True preserves the production safety gate that
    GhsPopLoader enforced. Operators opt OUT for casual / dev work
    on non-COG rasters."""
    p = RasterGridLoaderParams(source_path="/x.tif", feature_type_id=str(uuid4()))
    assert p.validate_as_cog is True


@pytest.mark.unit
def test_validate_as_cog_true_runs_validator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``validate_as_cog=True`` invokes ``rio_cogeo.cog_validate``
    once on the source path. Catches the regression where the gate
    is silently skipped (Codex M10.6.4 finding #4)."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(src_tif, pixels=np.array([[1.0]], dtype="float32"))

    calls: list[str] = []

    def _spy(path: str, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(path)
        return (True, [], [])

    import rio_cogeo.cogeo as _rc

    monkeypatch.setattr(_rc, "cog_validate", _spy)

    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        validate_as_cog=True,
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(box(0.0, 3.0, 1.0, 4.0))}
    )
    assert calls == [str(src_tif)], (
        f"expected exactly one cog_validate call on {src_tif}; got {calls!r}"
    )


@pytest.mark.unit
def test_validate_as_cog_false_skips_validator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``validate_as_cog=False`` bypasses the validator — required
    for casual / dev workflows on non-COG fixtures."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(src_tif, pixels=np.array([[1.0]], dtype="float32"))

    called = {"n": 0}

    def _spy(*args, **kwargs):  # type: ignore[no-untyped-def]
        called["n"] += 1
        return (True, [], [])

    import rio_cogeo.cogeo as _rc

    monkeypatch.setattr(_rc, "cog_validate", _spy)

    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        validate_as_cog=False,
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(box(0.0, 3.0, 1.0, 4.0))}
    )
    assert called["n"] == 0, "validator was called when validate_as_cog=False"


@pytest.mark.unit
def test_validate_as_cog_failure_raises_clear_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When cog_validate reports the raster as invalid, derive
    raises with both the path and the validator's errors so the
    operator can act."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(src_tif, pixels=np.array([[1.0]], dtype="float32"))

    def _spy(*args, **kwargs):  # type: ignore[no-untyped-def]
        return (False, ["missing tile structure", "no overviews"], [])

    import rio_cogeo.cogeo as _rc

    monkeypatch.setattr(_rc, "cog_validate", _spy)

    p = RasterGridLoaderParams(source_path=str(src_tif), feature_type_id=str(uuid4()))
    ctx = _make_ctx(p.model_dump(), tmp_path)
    with pytest.raises(ValueError, match="not a valid Cloud-Optimized"):
        RasterGridLoader().derive(
            ctx, {"region": _make_region_upstream(box(0.0, 3.0, 1.0, 4.0))}
        )


# ---- overlap-fraction contract: every grid_method emits both ----------


@pytest.mark.unit
def test_metric_regular_cells_carry_both_overlap_fractions(tmp_path: Path) -> None:
    """Every emitted cell records both fractions, whatever the grid_method."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.arange(1, 17, dtype="float32").reshape(4, 4),
    )
    region_polygon = box(0.5, 0.5, 3.5, 3.5)
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        nodata_policy="zero",
        grid_method="metric_regular",
        value_semantics="count",
        grid_size_m=100_000.0,
        grid_crs="EPSG:3857",
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    upstreams = {"region": _make_region_upstream(region_polygon)}
    batch = RasterGridLoader().derive(ctx, upstreams)
    assert batch.features
    fractions = [
        f.attributes_json["analysis_region_overlap_fraction"] for f in batch.features
    ]
    assert all(0.0 <= frac <= 1.0 for frac in fractions)
    # The lattice straddles the region, so there are both interior and boundary cells.
    assert any(frac == pytest.approx(1.0) for frac in fractions)
    assert any(0.0 < frac < 0.999 for frac in fractions)
    feat = batch.features[0]
    assert feat.attributes_json["grid_method"] == "metric_regular"
    grid_id = feat.attributes_json["grid_id"]
    assert len(grid_id) == 64
    assert feat.attributes_json["cell_key"].startswith(f"{grid_id}:")
    assert feat.source_record_ref.startswith(f"m{grid_id}_")
    assert "acquisition_region_overlap_fraction" in feat.attributes_json
    assert "area_km2" in feat.attributes_json
    assert "area_intersection_pct" not in feat.attributes_json

    columnar = RasterGridLoader().derive_columnar(ctx, upstreams)
    assert isinstance(columnar, ColumnarCuratedBatch)
    materialized = columnar.materialize()
    assert materialized.features == batch.features
    assert materialized.observations == batch.observations
    assert materialized.relationships == batch.relationships


@pytest.mark.unit
def test_metric_regular_cell_key_names_the_emitted_geometry(tmp_path: Path) -> None:
    """The durable key and footprint must use the same southward-row convention."""
    import pyproj
    import shapely.ops as sops

    from ghsci.loaders.builtins._grid_registry import GridDefinition

    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.arange(1, 17, dtype="float32").reshape(4, 4),
    )
    grid_crs = "EPSG:3857"
    grid_size_m = 100_000.0
    params = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        nodata_policy="zero",
        grid_method="metric_regular",
        value_semantics="count",
        grid_size_m=grid_size_m,
        grid_crs=grid_crs,
    )
    batch = RasterGridLoader().derive(
        _make_ctx(params.model_dump(), tmp_path),
        {"region": _make_region_upstream(box(0.5, 0.5, 3.5, 3.5))},
    )
    grid = GridDefinition(crs=grid_crs, cell_size_m=grid_size_m)
    to_grid = pyproj.Transformer.from_crs(
        "EPSG:4326", grid_crs, always_xy=True
    ).transform
    for feature in batch.features:
        row = int(feature.attributes_json["row"])
        col = int(feature.attributes_json["col"])
        assert feature.attributes_json["cell_key"] == grid.cell_key(row, col)
        footprint = sops.transform(
            to_grid, shapely.wkb.loads(bytes.fromhex(feature.geometry_wkb_hex))
        )
        assert footprint.bounds == pytest.approx(grid.cell_bounds(row, col), abs=1e-6)


@pytest.mark.unit
def test_metric_regular_identity_changes_with_grid_definition(tmp_path: Path) -> None:
    """Row/col alone cannot identify a cell when CRS or grain changes."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.arange(1, 17, dtype="float32").reshape(4, 4),
    )
    region = _make_region_upstream(box(1.5, 1.5, 2.5, 2.5))
    feature_type_id = str(uuid4())

    def refs(size_m: float) -> tuple[str, set[str]]:
        params = RasterGridLoaderParams(
            source_path=str(src_tif),
            feature_type_id=feature_type_id,
            attribute_key="population_total",
            unit="people",
            nodata_policy="zero",
            grid_method="metric_regular",
            value_semantics="count",
            grid_size_m=size_m,
            grid_crs="EPSG:3857",
        )
        batch = RasterGridLoader().derive(
            _make_ctx(params.model_dump(), tmp_path), {"region": region}
        )
        grid_ids = {str(f.attributes_json["grid_id"]) for f in batch.features}
        assert len(grid_ids) == 1
        return grid_ids.pop(), {f.source_record_ref for f in batch.features}

    grid_50, refs_50 = refs(50_000.0)
    grid_60, refs_60 = refs(60_000.0)
    assert grid_50 != grid_60
    assert refs_50.isdisjoint(refs_60)


@pytest.mark.unit
def test_metric_regular_rejects_an_unbounded_candidate_lattice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.loaders.builtins import _raster_grid_strategies as strategies

    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.arange(1, 17, dtype="float32").reshape(4, 4),
    )
    params = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        grid_method="metric_regular",
        value_semantics="count",
        grid_size_m=100_000.0,
        grid_crs="EPSG:3857",
    )
    monkeypatch.setattr(strategies, "MAX_MATERIALIZED_GRID_CELLS", 1)
    with pytest.raises(ValueError, match="city-scale ceiling"):
        RasterGridLoader().derive(
            _make_ctx(params.model_dump(), tmp_path),
            {"region": _make_region_upstream(box(0.5, 0.5, 3.5, 3.5))},
        )


@pytest.mark.unit
def test_estimate_retained_cells_bounds_the_true_count() -> None:
    """A 10 km square at 100 m: at worst 101² cells intersect (offset lattice).

    The estimate must cover that worst case (a shortfall would admit an
    oversized batch) without over-counting so far it rejects reasonable
    regions — the boundary term is a margin, not a multiplier."""
    from ghsci.loaders.builtins._grid_allocation import estimate_retained_cells

    estimate = estimate_retained_cells(1e8, 40_000.0, 100.0)
    assert estimate >= 101 * 101
    assert estimate < 12_000


@pytest.mark.unit
def test_metric_regular_admits_a_region_whose_bbox_alone_busts_the_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Mexico City shape: a diagonal region whose bbox row×col product is
    over the ceiling while the cells it actually retains are under. The old
    bbox-product guard refused it; the area-based guard must not."""
    from shapely.geometry import Polygon

    from ghsci.loaders.builtins import _raster_grid_strategies as strategies

    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.full((4, 4), 10.0, dtype="float32"),
    )
    params = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        grid_method="metric_regular",
        value_semantics="count",
        grid_size_m=10_000.0,
        grid_crs="EPSG:3857",
    )
    # Right triangle over ~3°×3°: bbox ≈ 34×34 ≈ 1,156 candidates, retained
    # estimate ≈ 1,020. A ceiling of 1,100 sits between the two.
    monkeypatch.setattr(strategies, "MAX_MATERIALIZED_GRID_CELLS", 1_100)
    batch = RasterGridLoader().derive(
        _make_ctx(params.model_dump(), tmp_path),
        {"region": _make_region_upstream(Polygon([(0, 0), (3, 0), (3, 3)]))},
    )
    assert batch.features
    assert len(batch.features) <= 1_100
    assert len(batch.observations) == len(batch.features)


@pytest.mark.unit
def test_metric_regular_still_rejects_a_degenerate_bbox_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shape can pass the retained-memory estimate while its bbox makes the
    fishnet scan itself intractable; the CPU bound still refuses it."""
    from ghsci.loaders.builtins import _raster_grid_strategies as strategies

    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.arange(1, 17, dtype="float32").reshape(4, 4),
    )
    params = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        grid_method="metric_regular",
        value_semantics="count",
        grid_size_m=10_000.0,
        grid_crs="EPSG:3857",
    )
    monkeypatch.setattr(strategies, "MAX_MATERIALIZED_GRID_CELLS", 1)
    monkeypatch.setattr(strategies, "estimate_retained_cells", lambda *a: 0)
    with pytest.raises(ValueError, match="intractable"):
        RasterGridLoader().derive(
            _make_ctx(params.model_dump(), tmp_path),
            {"region": _make_region_upstream(box(0.5, 0.5, 3.5, 3.5))},
        )


@pytest.mark.unit
def test_metric_regular_full_cell_population_is_invariant_to_buffer(
    tmp_path: Path,
) -> None:
    """The same physical lattice cell must carry the same full-cell population no
    matter how far out the acquisition buffer reached.

    This used to fail twice over. The value was clipped to the acquisition polygon, so
    a boundary cell's population depended on the buffer — and with ``buffer_m=0`` it
    arrived already boundary-discounted, which the coverage weighting would then have
    discounted a *second* time. And the lattice was anchored to the region's bounds, so
    the same square was renumbered whenever the buffer moved and "the same cell" did
    not survive the comparison. Cells are matched here by their lattice ref, which is
    now a function of ``grid_crs`` and ``grid_size_m`` alone."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.arange(1, 17, dtype="float32").reshape(4, 4),
        origin=(0.0, 4.0),
    )
    analysis = box(1.0, 1.0, 2.0, 2.0)

    def cells(buffered: Any) -> dict[str, tuple[float, float]]:
        region_result, _ = _make_region_upstream_with_refs(
            {"project_region": analysis, "project_region_buffered": buffered}
        )
        p = RasterGridLoaderParams(
            source_path=str(src_tif),
            feature_type_id=str(uuid4()),
            region_record_ref="project_region_buffered",
            analysis_region_record_ref="project_region",
            attribute_key="population_total",
            unit="people",
            nodata_policy="zero",
            grid_method="metric_regular",
            value_semantics="count",
            grid_size_m=40_000.0,
            grid_crs="EPSG:32631",
        )
        batch = RasterGridLoader().derive(
            _make_ctx(p.model_dump(), tmp_path), {"region": region_result}
        )
        obs = {o.feature_id: o.value_numeric or 0.0 for o in batch.observations}
        return {
            f.source_record_ref: (
                obs[f.id],
                f.attributes_json["analysis_region_overlap_fraction"],
            )
            for f in batch.features
        }

    tight = cells(box(0.8, 0.8, 2.2, 2.2))
    wide = cells(box(0.2, 0.2, 3.2, 3.2))
    none = cells(analysis)

    shared = set(tight) & set(wide) & set(none)
    assert shared, "the same lattice cells must appear under every buffer"
    for ref in shared:
        assert tight[ref][0] == pytest.approx(wide[ref][0], rel=1e-9), ref
        assert tight[ref][0] == pytest.approx(none[ref][0], rel=1e-9), ref
        assert tight[ref][1] == pytest.approx(wide[ref][1], abs=1e-12), ref
        assert tight[ref][1] == pytest.approx(none[ref][1], abs=1e-12), ref
    # And at least one of them is a genuine boundary cell, or this proves nothing.
    assert any(0.0 < none[ref][1] < 1.0 for ref in shared)


@pytest.mark.unit
def test_metric_regular_boundary_cells_bring_the_people_their_pixels_put_inside(
    tmp_path: Path,
) -> None:
    """A fishnet cell straddling the region boundary brings the share of its people
    that the SOURCE PIXELS put inside the region, not its area share. Here everyone
    lives in the western half of the raster and the region is exactly that half, so
    the region holds all 400 people whatever the fishnet; by area, the cells across
    the boundary would have dropped some of them."""
    src_tif = tmp_path / "ras.tif"
    pixels = np.zeros((8, 8), dtype="float32")  # lon -2..6, lat -2..6: room for cells
    pixels[3:5, 2:4] = 100.0  # lon 0..2, lat 1..3: 4 pixels x 100 people
    _make_synthetic_raster(src_tif, pixels=pixels, origin=(-2.0, 6.0))
    region = box(0.0, 1.0, 2.0, 3.0)
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        nodata_policy="zero",
        grid_method="metric_regular",
        value_semantics="count",
        grid_size_m=150_000.0,  # cells straddle lon 2 at an offset from the pixels
        grid_crs="EPSG:3857",  # axis-aligned with lon/lat: exact edges both ways
    )
    batch = RasterGridLoader().derive(
        _make_ctx(p.model_dump(), tmp_path), {"region": _make_region_upstream(region)}
    )
    population = {o.feature_id: o.value_numeric or 0.0 for o in batch.observations}
    by_share = math.fsum(
        population[f.id] * f.attributes_json["analysis_region_overlap_fraction"]
        for f in batch.features
    )
    by_area = math.fsum(
        population[f.id] * f.attributes_json["analysis_region_area_fraction"]
        for f in batch.features
    )
    straddling = [
        f
        for f in batch.features
        if 0.0 < f.attributes_json["analysis_region_area_fraction"] < 1.0
    ]
    assert straddling, "no cell straddles the boundary, so this proves nothing"
    assert by_share == pytest.approx(400.0, rel=1e-6)
    assert abs(by_area - 400.0) > 1.0


@pytest.mark.unit
def test_metric_regular_fails_when_a_cell_outruns_the_raster(tmp_path: Path) -> None:
    """A cell inside the analysis region but not fully covered by the raster is a data
    provisioning failure, not a smaller number.

    Counting the uncovered part as zero people would understate the region silently —
    and a ``quality_flag`` would not help, because every consumer that did not
    explicitly filter on it would still sum the short count."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(src_tif, pixels=np.full((4, 4), 10.0, dtype="float32"))
    # The analysis region runs to the raster's own edge, so the lattice cells covering
    # it necessarily hang off the data.
    region_polygon = box(3.0, 3.0, 4.0, 4.0)
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        nodata_policy="zero",
        grid_method="metric_regular",
        value_semantics="count",
        grid_size_m=60_000.0,
        grid_crs="EPSG:32631",
    )
    with pytest.raises(ValueError, match="extends beyond the source raster"):
        RasterGridLoader().derive(
            _make_ctx(p.model_dump(), tmp_path),
            {"region": _make_region_upstream(region_polygon)},
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    "overrides",
    [
        {"round_value": True},
        {"pixel_inclusion": "centroid"},
        {"min_intersection_pct": 0.5},
    ],
)
def test_metric_regular_rejects_raster_pixel_only_options(
    overrides: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError, match="metric_regular|raster_pixels"):
        RasterGridLoaderParams(
            source_path="/x.tif",
            feature_type_id=str(uuid4()),
            grid_method="metric_regular",
            value_semantics="count",
            grid_size_m=100.0,
            **overrides,
        )


@pytest.mark.unit
@pytest.mark.parametrize("semantics", [None, "density"])
def test_metric_regular_requires_extensive_count_semantics(
    semantics: str | None,
) -> None:
    with pytest.raises(ValidationError, match="value_semantics='count'"):
        RasterGridLoaderParams(
            source_path="/x.tif",
            feature_type_id=str(uuid4()),
            grid_method="metric_regular",
            grid_size_m=100.0,
            value_semantics=semantics,  # type: ignore[arg-type]
        )


@pytest.mark.unit
def test_metric_regular_without_grid_crs_uses_auto_utm(tmp_path: Path) -> None:
    """``metric_regular`` with no explicit ``grid_crs`` builds cells in the
    region's auto-picked local UTM (``resolve_metric_crs`` fallback) — it no
    longer requires an explicit CRS, so the UI can offer the strategy with only
    method + cell size."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.arange(1, 17, dtype="float32").reshape(4, 4),
    )
    # Region near 0°,0° → UTM zone 31N (EPSG:32631).
    region_polygon = box(0.5, 0.5, 3.5, 3.5)
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        grid_method="metric_regular",
        value_semantics="count",
        grid_size_m=100_000.0,
        # grid_crs intentionally omitted
    )
    assert p.grid_crs is None  # validates without an explicit CRS
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(region_polygon)}
    )
    assert batch.features  # cells built in the auto-UTM fishnet
    assert all(
        f.attributes_json["grid_method"] == "metric_regular" for f in batch.features
    )


@pytest.mark.unit
def test_metric_regular_runs_against_a_projected_raster(tmp_path: Path) -> None:
    """``metric_regular`` over a raster in a PROJECTED CRS — the shipped population case.

    Regression: the strategy passed a bare ``Polygon`` to ``densify_segment_length_m``,
    which iterates its samples, so any projected raster raised ``TypeError: 'Polygon'
    object is not iterable``. Nothing caught it because a geographic raster returns early
    via ``_is_epsg_4326`` before the loop, and every other ``metric_regular`` test here
    uses EPSG:4326 — so the entire corpus was blind to the one CRS class that reaches it.
    GHS-POP, the product this mode exists to grid, is ESRI:54009.
    """
    import pyproj
    import shapely.ops as sops

    src_tif = tmp_path / "mollweide.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.arange(1, 65, dtype="float32").reshape(8, 8),
        origin=(0.0, 8000.0),
        pixel_size=1000.0,
        crs="ESRI:54009",
    )
    to_4326 = pyproj.Transformer.from_crs(
        "ESRI:54009", "EPSG:4326", always_xy=True
    ).transform
    # A small region in the middle of the raster, with margin on every side: the fishnet
    # is anchored to the auto-UTM origin, so its cells do NOT nest in the Mollweide
    # raster and a boundary cell can reach a full cell-width past the region. Without
    # the margin the extent guard fires — correctly — and masks what this test is for.
    region_polygon = sops.transform(to_4326, box(3000.0, 3000.0, 5000.0, 5000.0))

    params = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        grid_method="metric_regular",
        value_semantics="count",
        grid_size_m=1000.0,
    )
    batch = RasterGridLoader().derive(
        _make_ctx(params.model_dump(), tmp_path),
        {"region": _make_region_upstream(region_polygon)},
    )
    assert batch.features
    assert all(
        f.attributes_json["grid_method"] == "metric_regular" for f in batch.features
    )
    # Area weighting still conserves: the fishnet covers only part of the raster, so the
    # allocated total must be positive and no more than the source's.
    allocated = sum(obs.value_numeric or 0.0 for obs in batch.observations)
    assert 0.0 < allocated <= sum(range(1, 65)) + 1e-9


# ---- external_file_reports (raw-zone inventory hook) ----------------------


def test_external_file_reports_mode_a_reports_the_source_raster() -> None:
    """Mode A (upload): one report for source_path, no fetch metadata."""
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader

    reports = RasterGridLoader.external_file_reports({"source_path": "/data/pop.tif"})
    assert len(reports) == 1
    assert str(reports[0].path) == "/data/pop.tif"
    assert reports[0].format == "geotiff"
    assert reports[0].metadata_json == {}


def test_external_file_reports_mode_b_carries_fetch_provenance() -> None:
    """Mode B: the runner calls this with the post-resolve params (injected
    source_path = the downloaded clip); the product the file IS rides in metadata, not
    the year a project asked for (the file is shared by every request that resolves to
    it, and the asset row is registered once)."""
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader

    resolved = {
        "provider": "worldpop",
        "variant": "constrained",
        "year": 2025,
        "release": "R2025A",
        "projection": None,
        "countries": ["ESP"],
    }
    reports = RasterGridLoader.external_file_reports(
        {
            "source_path": "/cache/population/worldpop_es_2025_clip.tif",
            "fetch": {"provider": "worldpop", "year": 2026},
            "fetch_resolved": resolved,
        }
    )
    assert len(reports) == 1
    assert reports[0].metadata_json == {"fetch": resolved}


def test_external_file_reports_empty_without_source_path() -> None:
    """No source_path (the hook ran before resolve injected it, or a stub) —
    report nothing rather than a bogus path."""
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader

    assert RasterGridLoader.external_file_reports({}) == []


# ---- mixed valid/nodata cells: the valid population must survive ---------


def _mixed_nodata_metric_batch(tmp_path: Path, policy: str) -> Any:
    """A metric_regular cell straddling valid pixels AND nodata.

    4x4 raster of 1-degree pixels: the left half is populated (25 people each), the
    right half is NoData. A 200 km fishnet cell over the middle therefore covers both.
    """
    src_tif = tmp_path / "mixed.tif"
    pixels = np.full((4, 4), 25.0, dtype="float32")
    pixels[:, 2:] = -200.0  # right half is NoData
    _make_synthetic_raster(src_tif, pixels=pixels, nodata=-200.0)
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        nodata_policy=policy,  # type: ignore[arg-type]
        grid_method="metric_regular",
        value_semantics="count",
        grid_size_m=200_000.0,
        grid_crs="EPSG:32631",
    )
    return RasterGridLoader().derive(
        _make_ctx(p.model_dump(), tmp_path),
        {"region": _make_region_upstream(box(0.5, 0.5, 3.5, 3.5))},
    )


@pytest.mark.unit
def test_zero_nodata_policy_keeps_the_valid_pixels_population(tmp_path: Path) -> None:
    """A cell that is part valid, part NoData keeps what the valid pixels found.

    Under ``"zero"`` the NoData *portion* contributes zero — the rest of the cell does
    not. Writing the whole cell as 0.0 would throw away real population, which is a
    worse failure than the boundary bug this change exists to fix: it does not
    mis-apportion people at the edge, it deletes them.
    """
    batch = _mixed_nodata_metric_batch(tmp_path, "zero")
    obs = [o.value_numeric for o in batch.observations]
    assert obs, "expected cells"
    # At least one cell straddles the valid/NoData divide, and it must carry the
    # population its valid pixels contributed — strictly positive.
    assert any(v is not None and v > 0.0 for v in obs)
    assert sum(v for v in obs if v is not None) > 0.0


@pytest.mark.unit
def test_missing_nodata_policy_nulls_a_partially_covered_cell(tmp_path: Path) -> None:
    """Under ``"missing"`` a part-NoData cell's population is *unknown*, not partial:
    we cannot say how many people the un-modelled part holds, so the cell is null and
    the regional aggregate refuses rather than understating itself."""
    batch = _mixed_nodata_metric_batch(tmp_path, "missing")
    nulls = [o for o in batch.observations if o.value_numeric is None]
    assert nulls, "expected at least one null cell"
    assert all(o.quality_flag == "null" for o in nulls)


@pytest.mark.unit
def test_error_nodata_policy_rejects_a_partially_covered_cell(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="nodata_policy"):
        _mixed_nodata_metric_batch(tmp_path, "error")


@pytest.mark.unit
def test_derive_rejects_rotated_sheared_raster(tmp_path: Path) -> None:
    # pixel_box builds cells from the pixel size + origin only, so a rotated/sheared
    # (non-north-up) affine would silently mis-cell. The loader must fail loud.
    path = tmp_path / "rotated.tif"
    pixels = np.array([[1.0, 2.0], [3.0, 4.0]], dtype="float64")
    sheared = rasterio.Affine(1.0, 0.1, 0.0, 0.1, -1.0, 4.0)  # b=0.1, d=0.1
    profile: dict[str, Any] = {
        "driver": "GTiff",
        "height": pixels.shape[0],
        "width": pixels.shape[1],
        "count": 1,
        "dtype": pixels.dtype,
        "crs": "EPSG:4326",
        "transform": sheared,
    }
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(pixels, 1)

    region = box(0.0, 0.0, 2.0, 2.0)
    ctx = _make_ctx(
        {
            "source_path": str(path),
            "feature_type_id": str(FeatureTypeId(uuid4())),
            "attribute_key": "population_total",
            "unit": "people",
            "nodata_policy": "zero",
        },
        tmp_path,
    )
    with pytest.raises(ValueError, match="rotated/sheared"):
        RasterGridLoader().derive(ctx, {"region": _make_region_upstream(region)})


# ---- Track A: vectorised == scalar byte-parity -----------------------


def _call_scalar_and_vectorized(
    params: Any, ctx: LoaderContext, region_4326: Any
) -> tuple[Any, Any]:
    from ghsci.loaders.builtins._raster_grid_core import (
        _iterate_pixels_scalar_reference,
        iterate_pixels_vectorized,
    )
    from ghsci.storage.ids import FeatureId

    ft = FeatureTypeId(uuid4())
    rid = FeatureId(uuid4())
    scalar = _iterate_pixels_scalar_reference(ctx, params, region_4326, ft, rid)
    vector = iterate_pixels_vectorized(ctx, params, region_4326, ft, rid)
    return scalar, vector


def _projected_raster_and_region(tmp_path: Path) -> tuple[Path, Any]:
    """A small EPSG:32628 (UTM 28N) raster near Las Palmas + a 4326 region that,
    reprojected into the raster, straddles it — exercises densified reprojection."""
    import pyproj
    import shapely.ops

    path = tmp_path / "utm.tif"
    pixels = np.array(
        [[10.0, 20.0, 30.0], [40.0, 50.0, 60.0], [70.0, 80.0, 90.0]], dtype="float64"
    )
    _make_synthetic_raster(
        path,
        pixels=pixels,
        origin=(456000.0, 3100000.0),
        pixel_size=100.0,
        crs="EPSG:32628",
    )
    with rasterio.open(path) as src:
        bounds = src.bounds
        to_4326 = pyproj.Transformer.from_crs(
            src.crs, "EPSG:4326", always_xy=True
        ).transform
    footprint = shapely.ops.transform(to_4326, box(*bounds))
    # Shrink toward the centroid so some cells fall on the region boundary.
    region = footprint.intersection(footprint.centroid.buffer(0.0011))
    return path, region


@pytest.mark.unit
@pytest.mark.parametrize("pixel_inclusion", ["intersect", "centroid"])
@pytest.mark.parametrize("nodata_policy", ["zero", "missing"])
@pytest.mark.parametrize("round_value", [False, True])
def test_vectorized_iterate_pixels_is_byte_identical_4326(
    tmp_path: Path, pixel_inclusion: str, nodata_policy: str, round_value: bool
) -> None:
    path = tmp_path / "r.tif"
    pixels = np.array(
        [
            [1.4, 2.6, -999.0, 4.0],
            [5.5, 6.5, 7.0, 8.0],
            [9.0, 10.0, 11.0, 12.0],
            [13.0, 14.0, 15.0, 16.0],
        ],
        dtype="float64",
    )
    _make_synthetic_raster(path, pixels=pixels, nodata=-999.0)
    region = box(0.6, 0.6, 3.4, 3.4)  # interior + boundary cells
    params = RasterGridLoaderParams.model_validate(
        {
            "source_path": str(path),
            "feature_type_id": str(FeatureTypeId(uuid4())),
            "attribute_key": "population_total",
            "unit": "people",
            "nodata_policy": nodata_policy,
            "pixel_inclusion": pixel_inclusion,
            "round_value": round_value,
        }
    )
    ctx = _make_ctx(params.model_dump(), tmp_path)
    scalar, vector = _call_scalar_and_vectorized(params, ctx, region)
    assert scalar == vector
    assert len(scalar[0]) > 0  # actually emitted something


@pytest.mark.unit
def test_vectorized_iterate_pixels_is_byte_identical_projected(tmp_path: Path) -> None:
    path, region = _projected_raster_and_region(tmp_path)
    params = RasterGridLoaderParams.model_validate(
        {
            "source_path": str(path),
            "feature_type_id": str(FeatureTypeId(uuid4())),
            "attribute_key": "population_total",
            "unit": "people",
            "nodata_policy": "zero",
        }
    )
    ctx = _make_ctx(params.model_dump(), tmp_path)
    scalar, vector = _call_scalar_and_vectorized(params, ctx, region)
    assert scalar == vector
    assert len(scalar[0]) > 0


@pytest.mark.unit
def test_vectorized_iterate_pixels_min_intersection_pct_parity(tmp_path: Path) -> None:
    path = tmp_path / "r.tif"
    pixels = np.arange(1, 17, dtype="float64").reshape(4, 4)
    _make_synthetic_raster(path, pixels=pixels)
    region = box(0.6, 0.6, 3.4, 3.4)
    params = RasterGridLoaderParams.model_validate(
        {
            "source_path": str(path),
            "feature_type_id": str(FeatureTypeId(uuid4())),
            "attribute_key": "population_total",
            "unit": "people",
            "nodata_policy": "zero",
            "min_intersection_pct": 0.5,
        }
    )
    ctx = _make_ctx(params.model_dump(), tmp_path)
    scalar, vector = _call_scalar_and_vectorized(params, ctx, region)
    assert scalar == vector


@pytest.mark.unit
def test_vectorized_iterate_pixels_error_policy_parity(tmp_path: Path) -> None:
    # Both paths must raise identically on a NoData pixel inside the analysis region.
    path = tmp_path / "r.tif"
    pixels = np.array([[1.0, -999.0], [3.0, 4.0]], dtype="float64")
    _make_synthetic_raster(path, pixels=pixels, nodata=-999.0)
    region = box(0.0, 2.0, 2.0, 4.0)  # covers the whole raster
    params = RasterGridLoaderParams.model_validate(
        {
            "source_path": str(path),
            "feature_type_id": str(FeatureTypeId(uuid4())),
            "attribute_key": "population_total",
            "unit": "people",
            "nodata_policy": "error",
        }
    )
    ctx = _make_ctx(params.model_dump(), tmp_path)
    from ghsci.loaders.builtins._raster_grid_core import (
        _iterate_pixels_scalar_reference,
        iterate_pixels_vectorized,
    )
    from ghsci.storage.ids import FeatureId

    ft = FeatureTypeId(uuid4())
    rid = FeatureId(uuid4())
    with pytest.raises(ValueError, match="no data"):
        _iterate_pixels_scalar_reference(ctx, params, region, ft, rid)
    with pytest.raises(ValueError, match="no data"):
        iterate_pixels_vectorized(ctx, params, region, ft, rid)


@pytest.mark.unit
@pytest.mark.parametrize("pixel_inclusion", ["intersect", "centroid"])
@pytest.mark.parametrize("nodata_policy", ["zero", "missing"])
def test_vectorized_multi_stripe_is_byte_identical_and_row_major(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pixel_inclusion: str,
    nodata_policy: str,
) -> None:
    # Force many stripes so the stripe loop is genuinely exercised: output must stay
    # byte-identical to the single-read scalar path AND globally row-major.
    from ghsci.loaders.builtins import _raster_grid_core as core

    path = tmp_path / "r.tif"
    pixels = np.arange(1, 65, dtype="float64").reshape(8, 8)
    pixels[3, 3] = -999.0  # NoData inside the region
    _make_synthetic_raster(path, pixels=pixels, origin=(0.0, 8.0), nodata=-999.0)
    region = box(0.5, 0.5, 7.5, 7.5)
    params = RasterGridLoaderParams.model_validate(
        {
            "source_path": str(path),
            "feature_type_id": str(FeatureTypeId(uuid4())),
            "attribute_key": "population_total",
            "unit": "people",
            "nodata_policy": nodata_policy,
            "pixel_inclusion": pixel_inclusion,
        }
    )
    ctx = _make_ctx(params.model_dump(), tmp_path)
    from ghsci.storage.ids import FeatureId

    ft = FeatureTypeId(uuid4())
    rid = FeatureId(uuid4())

    scalar = core._iterate_pixels_scalar_reference(ctx, params, region, ft, rid)
    monkeypatch.setattr(core, "_MAX_STRIPE_PIXELS", 8)  # 1 row per stripe
    vector = core.iterate_pixels_vectorized(ctx, params, region, ft, rid)

    assert scalar == vector, "multi-stripe output diverged from the scalar reference"
    rows_cols = [
        (f.attributes_json["row"], f.attributes_json["col"]) for f in vector[0]
    ]
    assert rows_cols == sorted(rows_cols), "emission is not globally row-major"


@pytest.mark.unit
def test_vectorized_multi_stripe_error_policy_raises_on_first_row_major_pixel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two NoData pixels in different stripes: the error must name the FIRST in
    # row-major order, not whichever stripe happens to be processed.
    from ghsci.loaders.builtins import _raster_grid_core as core

    path = tmp_path / "r.tif"
    pixels = np.arange(1, 65, dtype="float64").reshape(8, 8)
    pixels[2, 5] = -999.0  # earlier in row-major order
    pixels[6, 1] = -999.0
    _make_synthetic_raster(path, pixels=pixels, origin=(0.0, 8.0), nodata=-999.0)
    region = box(0.0, 0.0, 8.0, 8.0)
    params = RasterGridLoaderParams.model_validate(
        {
            "source_path": str(path),
            "feature_type_id": str(FeatureTypeId(uuid4())),
            "attribute_key": "population_total",
            "unit": "people",
            "nodata_policy": "error",
        }
    )
    ctx = _make_ctx(params.model_dump(), tmp_path)
    from ghsci.storage.ids import FeatureId

    monkeypatch.setattr(core, "_MAX_STRIPE_PIXELS", 8)  # 1 row per stripe
    with pytest.raises(ValueError, match=r"px_2_5"):
        core.iterate_pixels_vectorized(
            ctx, params, region, FeatureTypeId(uuid4()), FeatureId(uuid4())
        )


@pytest.mark.unit
def test_stripe_height_aligns_to_block_height_and_covers_window(
    tmp_path: Path,
) -> None:
    from rasterio.windows import Window

    from ghsci.loaders.builtins._raster_grid_core import (
        iter_region_stripes,
        stripe_height,
    )

    path = tmp_path / "r.tif"
    _make_synthetic_raster(
        path, pixels=np.arange(1, 65, dtype="float64").reshape(8, 8), origin=(0.0, 8.0)
    )
    params = RasterGridLoaderParams.model_validate(
        {
            "source_path": str(path),
            "feature_type_id": str(FeatureTypeId(uuid4())),
            "attribute_key": "population_total",
            "unit": "people",
        }
    )
    with rasterio.open(path) as src:
        window = Window(0, 0, 8, 8)
        block_h = src.block_shapes[0][0]
        # A tiny budget still yields at least one whole block row.
        assert stripe_height(src, window, max_stripe_pixels=1) == block_h
        # Stripes tile the window exactly, in increasing row order, full width.
        stripes = list(iter_region_stripes(src, params, window, max_stripe_pixels=16))
        offs = [int(s.row_off) for _, s, _ in stripes]
        assert offs == sorted(offs)
        assert all(int(s.width) == 8 for _, s, _ in stripes)
        assert sum(int(s.height) for _, s, _ in stripes) == 8
        assert sum(d.shape[0] * d.shape[1] for d, _, _ in stripes) == 64


# ---- a population count is never negative ------------------------------------


def _count_params(src: Path, **extra: Any) -> dict[str, Any]:
    return RasterGridLoaderParams(
        source_path=str(src),
        feature_type_id=str(uuid4()),
        value_semantics="count",
        **extra,
    ).model_dump()


@pytest.mark.unit
def test_an_untagged_nodata_sentinel_in_a_count_raster_is_refused_not_summed(
    tmp_path: Path,
) -> None:
    """One -9999 whose NoData tag was lost would subtract 9,999 people from its cell
    (and from every aggregate above it) with no error: only a wholly negative cell
    used to raise, much later."""
    src = tmp_path / "ras.tif"
    pixels = np.array([[3.0, 4.0], [-9999.0, 5.0]], dtype="float32")
    _make_synthetic_raster(src, pixels=pixels, origin=(0.0, 2.0))  # no nodata tag
    ctx = _make_ctx(_count_params(src), tmp_path)

    with pytest.raises(
        ValueError, match=r"1 pixel\(s\).*negative values \(lowest -9999\)"
    ):
        RasterGridLoader().derive(
            ctx, {"region": _make_region_upstream(box(0.2, 0.2, 1.8, 1.8))}
        )


@pytest.mark.unit
def test_a_tagged_sentinel_is_nodata_and_small_noise_is_left_alone(
    tmp_path: Path,
) -> None:
    tagged = tmp_path / "tagged.tif"
    _make_synthetic_raster(
        tagged,
        pixels=np.array([[3.0, 4.0], [-9999.0, 5.0]], dtype="float32"),
        origin=(0.0, 2.0),
        nodata=-9999.0,
    )
    noisy = tmp_path / "noisy.tif"
    _make_synthetic_raster(
        noisy,
        pixels=np.array(
            [[3.0, 4.0], [-0.1, 5.0]], dtype="float32"
        ),  # resampling ringing
        origin=(0.0, 2.0),
    )
    region = _make_region_upstream(box(0.2, 0.2, 1.8, 1.8))

    for src in (tagged, noisy):
        # "zero": a tagged sentinel is NoData inside the analysis region, which the
        # default policy refuses; the point here is that it is skipped, not summed.
        ctx = _make_ctx(_count_params(src, nodata_policy="zero"), tmp_path)
        batch = RasterGridLoader().derive(ctx, {"region": region})
        assert len(batch.features) == 4


@pytest.mark.unit
def test_a_raster_that_is_not_a_count_may_hold_negatives(tmp_path: Path) -> None:
    """The guard is about counts of people; an elevation raster has below-sea-level
    pixels."""
    src = tmp_path / "dem.tif"
    _make_synthetic_raster(
        src,
        pixels=np.array([[3.0, -5.0], [-9999.0, 5.0]], dtype="float32"),
        origin=(0.0, 2.0),
    )
    params = RasterGridLoaderParams(
        source_path=str(src), feature_type_id=str(uuid4()), attribute_key="elevation_m"
    ).model_dump()

    batch = RasterGridLoader().derive(
        _make_ctx(params, tmp_path),
        {"region": _make_region_upstream(box(0.2, 0.2, 1.8, 1.8))},
    )

    assert len(batch.features) == 4


# ---- raster_pixels must not silently under-count -----------------------------


@pytest.mark.unit
def test_raster_pixels_refuses_a_raster_that_does_not_cover_the_analysis_region(
    tmp_path: Path,
) -> None:
    """The pixels the raster does not have produce no cells, so the grid is a short
    count with no error (a 4x4 raster of 10s over a region 75% off it gave 4 cells and
    a total for the quarter that existed). The lattice methods raise per cell."""
    src = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src, pixels=np.full((4, 4), 10.0, dtype="float32"), origin=(0.0, 4.0)
    )
    ctx = _make_ctx(_count_params(src), tmp_path)

    with pytest.raises(ValueError, match="extends beyond the source raster's extent"):
        RasterGridLoader().derive(
            ctx, {"region": _make_region_upstream(box(2.0, 2.0, 6.0, 6.0))}
        )
    with pytest.raises(ValueError, match="extends beyond the source raster's extent"):
        RasterGridLoader().derive_columnar(
            ctx, {"region": _make_region_upstream(box(2.0, 2.0, 6.0, 6.0))}
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    "grain",
    [
        {"grid_method": "raster_pixels"},
        {
            "grid_method": "metric_regular",
            "grid_size_m": 100.0,
            "grid_crs": "EPSG:32631",
        },
    ],
    ids=["raster_pixels", "fishnet"],
)
def test_an_upload_is_cited_as_a_dataset_only_when_the_file_is_that_dataset(
    tmp_path: Path, grain: dict[str, Any]
) -> None:
    """The UI always uploads under the GHS-POP preset, and only the Standard grid checks
    the file against it. A census raster read by a fishnet was then cited on the Data
    page as GHS-POP, JRC, CC-BY: a false citation. The run now records whether the file
    was PROVEN to be the dataset (CRS and pixel size), and only a proven one is cited."""
    region = {"region": _make_region_upstream(box(0.0002, 0.0002, 0.003, 0.003))}

    census = tmp_path / "census.tif"  # EPSG:4326, a 0.001 degree grid: not GHS-POP
    _make_synthetic_raster(
        census,
        pixels=np.full((16, 16), 10.0, dtype="float32"),
        origin=(-0.004, 0.008),
        pixel_size=0.001,
    )
    ghsl_like = tmp_path / "ghsl.tif"  # ESRI:54009 at 100 m: exactly GHS-POP's shape
    _make_synthetic_raster(
        ghsl_like,
        pixels=np.full((12, 12), 10.0, dtype="float32"),
        origin=(-400.0, 700.0),
        pixel_size=100.0,
        crs="ESRI:54009",
    )

    def source_of(raster: Path) -> dict[str, Any]:
        params = _count_params(raster, dataset_id="ghs_pop_2023a", **grain)
        batch = RasterGridLoader().derive(_make_ctx(params, tmp_path), region)
        return batch.details_json["population_source"]  # type: ignore[no-any-return]

    assert source_of(census) == {"dataset_id": "ghs_pop_2023a", "certified": False}
    assert source_of(ghsl_like) == {"dataset_id": "ghs_pop_2023a", "certified": True}


@pytest.mark.unit
def test_a_certification_that_promises_nothing_proves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``certification_mismatch`` finds no mismatch when nothing was promised, which is
    not proof: a dataset that declares neither a CRS nor a pixel size is never cited as
    verified."""
    import dataclasses

    import ghsci.loaders.builtins.raster_grid as raster_grid

    census = tmp_path / "census.tif"
    _make_synthetic_raster(census, pixels=np.full((4, 4), 10.0, dtype="float32"))
    vague = dataclasses.replace(
        raster_grid.get_population_dataset("ghs_pop_2023a"),
        expected_crs=None,
        expected_resolution=None,
    )
    monkeypatch.setattr(raster_grid, "get_population_dataset", lambda _id: vague)
    params = RasterGridLoaderParams.model_validate(
        _count_params(census, dataset_id="ghs_pop_2023a")
    )

    assert RasterGridLoader._certified(params, None) is False


@pytest.mark.unit
def test_raster_pixels_does_not_forgive_a_pixel_of_missing_region(
    tmp_path: Path,
) -> None:
    """A clip tool that rounds the extent can shave up to half a pixel off an edge. The
    check used to allow a whole pixel of slack, so a 0.9 pixel strip of the region
    simply produced no cells. Only reprojection rounding (about 1e-9 m) is forgiven."""
    src = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src, pixels=np.full((4, 4), 10.0, dtype="float32"), origin=(0.0, 4.0)
    )
    ctx = _make_ctx(_count_params(src), tmp_path)
    shaved = {"region": _make_region_upstream(box(0.0, 0.0, 4.9, 4.0))}

    with pytest.raises(ValueError, match="clip with a margin"):
        RasterGridLoader().derive(ctx, shaved)
    with pytest.raises(ValueError, match="clip with a margin"):
        RasterGridLoader().derive_columnar(ctx, shaved)


@pytest.mark.unit
def test_raster_pixels_accepts_a_region_inside_the_raster_edge_to_edge(
    tmp_path: Path,
) -> None:
    src = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src, pixels=np.full((4, 4), 10.0, dtype="float32"), origin=(0.0, 4.0)
    )
    ctx = _make_ctx(_count_params(src), tmp_path)

    batch = RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(box(0.0, 0.0, 4.0, 4.0))}
    )

    assert len(batch.features) == 16


# ---- resample_m: legacy GHSCI's population grid -------------------------------
#
# Legacy clips the population raster to the buffered region's bounds with
# gdal.Translate(projWin=...) and resamples the clip with GDAL's sum onto a lattice in
# the project CRS (calculate_default_transform(resolution=)); its pixels are the cells.

_MOLLWEIDE_ORIGIN = (-1442700.0, 3433000.0)  # a GHS-POP tile corner near Las Palmas


def _mollweide_counts(path: Path) -> np.ndarray:
    """A 40 x 40 GHS-POP-like raster (100 m, ESRI:54009) with a NoData corner."""
    pixels = np.random.default_rng(7).gamma(2.0, 30.0, size=(40, 40))
    pixels[:6, :6] = -200.0
    _make_synthetic_raster(
        path,
        pixels=pixels,
        origin=_MOLLWEIDE_ORIGIN,
        pixel_size=100.0,
        crs="ESRI:54009",
        nodata=-200.0,
    )
    return pixels


def _mollweide_regions() -> tuple[Any, Any]:
    """(buffered acquisition, analysis) polygons in EPSG:4326, inside the raster."""
    import pyproj
    import shapely.ops

    x0, y0 = _MOLLWEIDE_ORIGIN
    to_4326 = pyproj.Transformer.from_crs(
        "ESRI:54009", "EPSG:4326", always_xy=True
    ).transform
    analysis = box(x0 + 1234.5, y0 - 2765.4, x0 + 2789.1, y0 - 1210.7)
    return (
        shapely.ops.transform(to_4326, analysis.buffer(437.0)),
        shapely.ops.transform(to_4326, analysis),
    )


def _resample_params(src: Path, **overrides: Any) -> RasterGridLoaderParams:
    return RasterGridLoaderParams(
        **{
            "source_path": str(src),
            "feature_type_id": str(uuid4()),
            "attribute_key": "population_total",
            "unit": "people",
            "grid_method": "raster_pixels",
            "value_semantics": "count",
            "nodata_policy": "zero",
            "validate_as_cog": False,
            "resample_m": 100.0,
            "resample_crs": "EPSG:32628",
            "round_value": True,
            **overrides,
        }
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("bounds", "expected"),
    [
        # Outward to whole pixels: the corner snaps down, the size rounds up.
        ((15.0, 925.0, 47.0, 985.0), (1, 1, 4, 7)),
        # GDAL's 0.001-pixel tolerance: a bound a ten-thousandth of a pixel past an
        # edge does not pull in the next pixel, on either side.
        ((19.999, 919.999, 50.001, 980.001), (2, 2, 3, 6)),
        # Exactly on the edges: nothing extra.
        ((20.0, 920.0, 50.0, 980.0), (2, 2, 3, 6)),
    ],
)
def test_resample_clip_window_follows_gdal_translate_projwin(
    bounds: tuple[float, float, float, float], expected: tuple[int, int, int, int]
) -> None:
    from ghsci.loaders.builtins._raster_grid_resample import projwin_window

    window = projwin_window(bounds, from_origin(0.0, 1000.0, 10.0, 10.0))

    assert (window.col_off, window.row_off, window.width, window.height) == expected


@pytest.mark.unit
def test_resampled_raster_is_legacys_reproject_raster(tmp_path: Path) -> None:
    """Bit for bit what legacy's file-based chain writes: gdal.Translate's clip to a
    GeoTIFF, then ``_utils.reproject_raster`` (transcribed) to another GeoTIFF."""
    import pyproj
    import shapely.ops
    from rasterio.warp import Resampling, calculate_default_transform, reproject

    from ghsci.loaders.builtins._raster_grid_resample import (
        projwin_window,
        resampled_source,
    )

    src_tif = tmp_path / "pop_54009.tif"
    _mollweide_counts(src_tif)
    buffered, analysis = _mollweide_regions()

    clip_tif, warp_tif = tmp_path / "clip.tif", tmp_path / "warp.tif"
    with rasterio.open(src_tif) as src:
        to_src = pyproj.Transformer.from_crs("EPSG:4326", src.crs, always_xy=True)
        window = projwin_window(
            shapely.ops.transform(to_src.transform, buffered).bounds, src.transform
        )
        profile = src.meta | {
            "width": window.width,
            "height": window.height,
            "transform": src.window_transform(window),
        }
        with rasterio.open(clip_tif, "w", **profile) as dst:
            dst.write(src.read(1, window=window), 1)
    with rasterio.open(clip_tif) as src:
        transform, width, height = calculate_default_transform(
            src.crs,
            "EPSG:32628",
            src.width,
            src.height,
            *src.bounds,
            resolution=(100.0, 100.0),
        )
        kwargs = src.meta.copy()
        kwargs.update(
            {
                "crs": "EPSG:32628",
                "transform": transform,
                "width": width,
                "height": height,
            }
        )
        with rasterio.open(warp_tif, "w", **kwargs) as dst:
            reproject(
                source=rasterio.band(src, 1),
                destination=rasterio.band(dst, 1),
                src_transform=src.transform,
                src_crs=src.crs,
                dst_transform=transform,
                dst_crs="EPSG:32628",
                resampling=Resampling.sum,
            )

    params = _resample_params(src_tif)
    with (
        resampled_source(params, buffered, analysis) as (resampled, audit),
        rasterio.open(resampled.source_path) as ours,
        rasterio.open(warp_tif) as legacy,
    ):
        assert ours.transform == legacy.transform
        assert ours.crs == legacy.crs
        assert ours.nodata == legacy.nodata == -200.0
        assert ours.read(1).tobytes() == legacy.read(1).tobytes()
    assert resampled.band == 1
    assert audit is not None
    assert audit["source_window"] == [
        window.col_off,
        window.row_off,
        window.width,
        window.height,
    ]
    with rasterio.open(clip_tif) as clip:
        assert audit["source_bounds"] == list(clip.bounds)
    # GDAL's sum conserves the clip's total.
    assert audit["resampled_total"] == pytest.approx(audit["source_total"], rel=1e-12)


@pytest.mark.unit
def test_resample_m_cells_are_the_resampled_pixels(tmp_path: Path) -> None:
    """The cells are the resampled raster's pixels that touch the buffered region,
    with its values rounded (``round_value``), and the run records the resampling."""
    import pyproj

    from ghsci.loaders.builtins._raster_grid_resample import resampled_source

    src_tif = tmp_path / "pop_54009.tif"
    _mollweide_counts(src_tif)
    buffered, analysis = _mollweide_regions()
    params = _resample_params(src_tif)
    upstream, _ = _make_region_upstream_with_refs(
        {"project_region_buffered": buffered, "project_region": analysis}
    )
    region = {"region": upstream}
    params_dict = params.model_dump() | {
        "region_record_ref": "project_region_buffered",
        "analysis_region_record_ref": "project_region",
    }

    batch = RasterGridLoader().derive(_make_ctx(params_dict, tmp_path), region)
    columnar = RasterGridLoader().derive_columnar(
        _make_ctx(params_dict, tmp_path), region
    )

    with (
        resampled_source(params, buffered, analysis) as (resampled, _),
        rasterio.open(resampled.source_path) as ours,
    ):
        values, t = ours.read(1), ours.transform
    keys = {f.id: f.source_record_ref for f in batch.features}
    by_key = {
        keys[o.feature_id]: o.value_numeric
        for o in batch.observations
        if o.attribute_key == "population_total"
    }
    assert len(by_key) == len(batch.features) > 100
    for key, value in by_key.items():
        _, row, col = key.split("_")
        assert value == round(values[int(row), int(col)])
    # Each stored footprint is a resampled pixel: 100 m squares on its lattice.
    to_utm = pyproj.Transformer.from_crs("EPSG:4326", "EPSG:32628", always_xy=True)
    for feature in batch.features[:25]:
        xs, ys = to_utm.transform(
            *shapely.wkb.loads(bytes.fromhex(feature.geometry_wkb_hex)).exterior.xy
        )
        cols, rows = (np.array(xs) - t.c) / t.a, (np.array(ys) - t.f) / t.e
        assert np.allclose(cols, np.round(cols), atol=1e-6)
        assert np.allclose(rows, np.round(rows), atol=1e-6)
    assert batch.details_json["resample"]["crs"] == "EPSG:32628"
    assert batch.details_json["resample"]["cell_size_m"] == 100.0
    assert columnar.details_json["resample"] == batch.details_json["resample"]
    assert columnar.observations is not None
    assert {
        columnar.features.source_record_ref[i]: value
        for i, value in zip(
            columnar.observations.feature_idx,
            columnar.observations.value_numeric,
            strict=True,
        )
    } == by_key


_UTM_ORIGIN = (400000.0, 3110000.0)  # 10 m pixels in EPSG:32628, near Las Palmas


def _utm_split_case(tmp_path: Path) -> tuple[Path, Any, Any]:
    """A 10 m raster in EPSG:32628 whose people (1 per pixel) live only on the pixels
    inside the analysis box, and (buffered, analysis) polygons in EPSG:4326.

    The buffered box's corner is a source-pixel corner, so the 100 m resampled lattice
    starts there, and the analysis box's edges lie 50 m into its cells: on source-pixel
    boundaries through the middle of the resampled cells."""
    import pyproj
    import shapely.ops

    x0, y0 = _UTM_ORIGIN
    buffered = box(x0 + 500.0, y0 - 2500.0, x0 + 2500.0, y0 - 500.0)
    analysis = box(x0 + 1050.0, y0 - 1950.0, x0 + 1950.0, y0 - 1050.0)
    xs = x0 + 5.0 + 10.0 * np.arange(300)
    ys = y0 - 5.0 - 10.0 * np.arange(300)
    inside = ((xs > analysis.bounds[0]) & (xs < analysis.bounds[2]))[None, :] & (
        (ys > analysis.bounds[1]) & (ys < analysis.bounds[3])
    )[:, None]
    path = tmp_path / "pop_32628.tif"
    _make_synthetic_raster(
        path,
        pixels=inside.astype("float32"),
        origin=_UTM_ORIGIN,
        pixel_size=10.0,
        crs="EPSG:32628",
        nodata=-200.0,
    )
    to_4326 = pyproj.Transformer.from_crs(
        "EPSG:32628", "EPSG:4326", always_xy=True
    ).transform
    return (
        path,
        shapely.ops.transform(to_4326, shapely.segmentize(buffered, 10.0)),
        shapely.ops.transform(to_4326, shapely.segmentize(analysis, 10.0)),
    )


def _split_run(params: RasterGridLoaderParams, tmp_path: Path, buffered, analysis):
    upstream, _ = _make_region_upstream_with_refs(
        {"project_region_buffered": buffered, "project_region": analysis}
    )
    params_dict = params.model_dump() | {
        "region_record_ref": "project_region_buffered",
        "analysis_region_record_ref": "project_region",
    }
    return RasterGridLoader().derive_columnar(
        _make_ctx(params_dict, tmp_path), {"region": upstream}
    )


@pytest.mark.unit
def test_resampled_cells_split_their_people_on_the_source_pixels(
    tmp_path: Path,
) -> None:
    """A resampled cell (legacy GHSCI's Standard grid) is many source pixels: its
    people share is measured on them, not spread evenly over the cell. Here the people
    of every split cell sit on the source pixels inside the region's edge."""
    src_tif, buffered, analysis = _utm_split_case(tmp_path)
    batch = _split_run(_resample_params(src_tif), tmp_path, buffered, analysis)

    attributes = batch.features.attributes_json
    assert {attrs["population_share_basis"] for attrs in attributes} == {"pixels"}
    edge = [
        attrs
        for attrs in attributes
        if abs(attrs["analysis_region_area_fraction"] - 0.5) < 0.01
    ]
    assert len(edge) >= 4 * 8
    for attrs in edge:
        assert attrs["analysis_region_overlap_fraction"] >= 0.99
    # Cells wholly inside or outside keep their area fraction.
    for attrs in attributes:
        fraction = attrs["analysis_region_area_fraction"]
        if fraction in (0.0, 1.0):
            assert attrs["analysis_region_overlap_fraction"] == fraction


@pytest.mark.unit
def test_native_raster_pixels_keep_the_area_fraction_as_the_share(
    tmp_path: Path,
) -> None:
    """Without ``resample_m`` the cells are the source pixels: the area fraction is
    the people share, and nothing is measured again."""
    src_tif, buffered, analysis = _utm_split_case(tmp_path)
    params = _resample_params(src_tif, resample_m=None, resample_crs=None)
    batch = _split_run(params, tmp_path, buffered, analysis)

    attributes = batch.features.attributes_json
    assert {attrs["population_share_basis"] for attrs in attributes} == {"area"}
    for attrs in attributes:
        assert (
            attrs["analysis_region_overlap_fraction"]
            == attrs["analysis_region_area_fraction"]
        )


@pytest.mark.unit
def test_resample_m_without_crs_uses_the_regions_utm_zone(tmp_path: Path) -> None:
    from ghsci.loaders.builtins._raster_grid_resample import resampled_source

    src_tif = tmp_path / "pop_54009.tif"
    _mollweide_counts(src_tif)
    buffered, analysis = _mollweide_regions()

    with resampled_source(
        _resample_params(src_tif, resample_crs=None), buffered, analysis
    ) as (_, audit):
        assert audit is not None
        assert audit["crs"] == "EPSG:32628"  # Las Palmas, UTM zone 28N


@pytest.mark.unit
def test_resample_m_is_raster_pixels_only_and_counts_only(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="only to grid_method='raster_pixels'"):
        _resample_params(
            tmp_path / "x.tif",
            grid_method="metric_regular",
            grid_size_m=100.0,
            round_value=False,
        )
    with pytest.raises(ValidationError, match="counts only"):
        _resample_params(tmp_path / "x.tif", value_semantics=None)


@pytest.mark.unit
def test_unset_resample_m_leaves_the_aggregation_dump_unchanged() -> None:
    """Existing raster_pixels projects keep the drafts, freshness digests and loader
    parameters they had: an unset ``resample_m`` is not dumped at all."""
    from ghsci.settings.aggregation import NativeGridAggregation

    assert NativeGridAggregation(method="raster_pixels").model_dump() == {
        "method": "raster_pixels"
    }
    assert NativeGridAggregation(
        method="raster_pixels", resample_m=100.0
    ).model_dump() == {"method": "raster_pixels", "resample_m": 100.0}
