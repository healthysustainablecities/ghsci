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
from ghsci.loaders.result import LoaderRunResult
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
        relationship_region_record_ref="project_region",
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
    ("region_right_x", "expected_reported_cells"),
    [
        (1.05, 1),  # pixel 1 only 5% inside → dropped (<10%)
        (1.20, 2),  # pixel 1 20% inside → kept (≥10%)
    ],
)
def test_relationship_requires_10pct_cell_overlap(
    tmp_path: Path, region_right_x: float, expected_reported_cells: int
) -> None:
    """Legacy ``_12`` ≥10% rule: a grid cell is *reported* (gets the
    analysis-region containment edge) only when ≥10% of its area falls inside the
    analysis region — sliver border cells are dropped so they don't dilute the
    population-weighted city aggregates. All cells stay emitted (buffered)."""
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
        relationship_region_record_ref="project_region",
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(ctx, {"region": region_result})

    assert len(batch.features) == 4  # all buffered cells emitted
    assert len(batch.relationships) == expected_reported_cells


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


# ---- F15: raster_pixels_in_target_crs windows the read & bounds cells -----


@pytest.mark.unit
def test_reprojected_grid_bounds_cells_across_crs(tmp_path: Path) -> None:
    """``raster_pixels_in_target_crs`` reprojects a geographic-CRS source
    into a metric ``grid_crs``. The dest grid must be sized by
    ``calculate_default_transform`` over the WINDOWED read — the old code
    read the whole band and reused the source-CRS pixel size (~1 degree) as
    the metric resolution, exploding the array to ~10^5 columns. Assert the
    cell count is bounded and the geometry is stored in EPSG:4326."""
    src_tif = tmp_path / "ras.tif"
    # 2x2 raster in EPSG:4326 spanning (0,2)-(2,4) degrees.
    _make_synthetic_raster(
        src_tif,
        pixels=np.array([[1.0, 2.0], [3.0, 4.0]], dtype="float32"),
    )
    region_polygon = box(0.0, 2.0, 2.0, 4.0)
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        grid_method="raster_pixels_in_target_crs",
        grid_crs="EPSG:3857",
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(region_polygon)}
    )
    # Bounded — a 2x2 source reprojects to a handful of cells, not 10^5+.
    assert 0 < len(batch.features) <= 64
    assert all(o.attribute_key == "population_total" for o in batch.observations)
    geom = shapely.wkb.loads(bytes.fromhex(batch.features[0].geometry_wkb_hex))
    minx, miny, maxx, maxy = geom.bounds
    assert -180.0 <= minx <= 180.0 and -90.0 <= miny <= 90.0


# ---- area_intersection_pct contract: every grid_method emits it ----------


@pytest.mark.unit
def test_metric_regular_cells_carry_area_intersection_pct(tmp_path: Path) -> None:
    """``metric_regular`` cells carry ``area_intersection_pct`` (the
    cell∩region fraction in ``grid_crs``), per the params contract that
    EVERY emitted cell records it regardless of grid_method."""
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
        grid_method="metric_regular",
        grid_size_m=100_000.0,
        grid_crs="EPSG:3857",
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(region_polygon)}
    )
    assert batch.features
    pcts = [f.attributes_json["area_intersection_pct"] for f in batch.features]
    assert all(0.0 < pct <= 1.0 + 1e-9 for pct in pcts)
    # The snapped fishnet has both fully-interior and boundary cells.
    assert any(pct == pytest.approx(1.0) for pct in pcts)
    assert any(pct < 0.999 for pct in pcts)
    # Mode-specific attrs still present alongside the shared ones.
    feat = batch.features[0]
    assert feat.attributes_json["grid_method"] == "metric_regular"
    assert "area_km2" in feat.attributes_json


@pytest.mark.unit
def test_reprojected_cells_carry_area_intersection_pct(tmp_path: Path) -> None:
    """``raster_pixels_in_target_crs`` cells carry
    ``area_intersection_pct`` (the pixel∩region fraction in
    ``grid_crs``); centroid inclusion records 1.0 (binary in/out),
    matching the default ``raster_pixels`` convention."""
    src_tif = tmp_path / "ras.tif"
    _make_synthetic_raster(
        src_tif,
        pixels=np.array([[1.0, 2.0], [3.0, 4.0]], dtype="float32"),
    )
    region_polygon = box(0.0, 2.0, 2.0, 4.0)
    p = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        grid_method="raster_pixels_in_target_crs",
        grid_crs="EPSG:3857",
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = RasterGridLoader().derive(
        ctx, {"region": _make_region_upstream(region_polygon)}
    )
    assert batch.features
    for feat in batch.features:
        pct = feat.attributes_json["area_intersection_pct"]
        assert 0.0 < pct <= 1.0 + 1e-9
        assert feat.attributes_json["grid_method"] == "raster_pixels_in_target_crs"

    # Centroid inclusion: binary in/out — pct recorded as 1.0.
    p_centroid = RasterGridLoaderParams(
        source_path=str(src_tif),
        feature_type_id=str(uuid4()),
        attribute_key="population_total",
        unit="people",
        grid_method="raster_pixels_in_target_crs",
        grid_crs="EPSG:3857",
        pixel_inclusion="centroid",
    )
    ctx2 = _make_ctx(p_centroid.model_dump(), tmp_path)
    batch2 = RasterGridLoader().derive(
        ctx2, {"region": _make_region_upstream(region_polygon)}
    )
    assert batch2.features
    assert all(
        f.attributes_json["area_intersection_pct"] == 1.0 for f in batch2.features
    )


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
    source_path = the downloaded clip); the fetch intent rides in metadata."""
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader

    reports = RasterGridLoader.external_file_reports(
        {
            "source_path": "/cache/population/worldpop_es_2024_clip.tif",
            "fetch": {"provider": "worldpop", "year": 2024},
        }
    )
    assert len(reports) == 1
    assert reports[0].metadata_json == {"fetch": {"provider": "worldpop", "year": 2024}}


def test_external_file_reports_empty_without_source_path() -> None:
    """No source_path (the hook ran before resolve injected it, or a stub) —
    report nothing rather than a bogus path."""
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader

    assert RasterGridLoader.external_file_reports({}) == []
