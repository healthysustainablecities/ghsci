"""Tier 2 — GridLoader metric-CRS mode.

Covers the new ``cell_size_m`` + ``metric_crs`` knobs added for
legacy population-layer parity (M10.6.4 task #109): legacy v0
tessellates in 100 m metric squares (city's local metric CRS),
not in WGS84 degrees.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.wkb
from pydantic import ValidationError
from shapely.geometry import box

from ghsci.loaders.builtins.grid import GridLoader, GridLoaderParams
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


# ---- params validation -------------------------------------------


@pytest.mark.unit
def test_params_require_at_least_one_cell_size() -> None:
    """Either ``cell_size_deg`` or ``cell_size_m`` must be set."""
    with pytest.raises(ValidationError, match="exactly one"):
        GridLoaderParams(feature_type_id=str(uuid4()))


@pytest.mark.unit
def test_params_reject_both_cell_sizes() -> None:
    """Mutually exclusive — set one OR the other."""
    with pytest.raises(ValidationError, match="mutually exclusive"):
        GridLoaderParams(
            feature_type_id=str(uuid4()), cell_size_deg=0.001, cell_size_m=100.0
        )


@pytest.mark.unit
def test_params_metric_mode_requires_metric_crs() -> None:
    """``cell_size_m`` without ``metric_crs`` is meaningless — fail."""
    with pytest.raises(ValidationError, match="metric_crs"):
        GridLoaderParams(feature_type_id=str(uuid4()), cell_size_m=100.0)


@pytest.mark.unit
def test_params_reject_non_positive_cell_size_m() -> None:
    with pytest.raises(ValidationError, match="cell_size_m must be > 0"):
        GridLoaderParams(
            feature_type_id=str(uuid4()),
            cell_size_m=0,
            metric_crs="EPSG:3857",
        )


# ---- metric-mode derive -------------------------------------------


@pytest.mark.unit
def test_metric_mode_produces_cells_with_metric_area_close_to_target(
    tmp_path: Path,
) -> None:
    """A 1 km × 1 km region tessellated at 100 m in EPSG:3857 should
    produce a 10 × 10 grid of cells, each ~10,000 m² ground area.
    Validates that the metric tessellation walks correctly."""
    # Pick a region near the equator so EPSG:4326 ≈ EPSG:3857 distortion
    # is minimal — makes the assertion simpler.
    # 0.009° ≈ 1 km at the equator.
    region_4326 = box(0.0, 0.0, 0.009, 0.009)
    region_upstream = _make_region_upstream(region_4326)

    p = GridLoaderParams(
        feature_type_id=str(uuid4()),
        cell_size_m=100.0,
        metric_crs="EPSG:3857",
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = GridLoader().derive(ctx, {"region": region_upstream})

    # Expect roughly a 10×10 grid (could be 11×11 due to bbox rounding).
    n_cells = len(batch.features)
    assert 90 <= n_cells <= 130, f"got {n_cells} cells; expected ~100"

    # Each cell's reprojected metric area should be ~10,000 m². Use
    # the same projection as construction.
    import geopandas as gpd

    geoms_4326 = [
        shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)) for f in batch.features
    ]
    gdf = gpd.GeoDataFrame(geometry=geoms_4326, crs="EPSG:4326").to_crs("EPSG:3857")
    areas = gdf.geometry.area.values
    # Most cells should be very close to 100m × 100m = 10,000 m²
    median_area = float(sorted(areas)[len(areas) // 2])
    assert 9_500 < median_area < 10_500, (
        f"median cell area {median_area:.0f} m² — expected ~10,000"
    )


@pytest.mark.unit
def test_metric_mode_emits_one_containment_per_cell(tmp_path: Path) -> None:
    """Each cell pairs with exactly one region→cell containment edge,
    same invariant as degree mode."""
    region_4326 = box(0.0, 0.0, 0.009, 0.009)
    region_upstream = _make_region_upstream(region_4326)
    p = GridLoaderParams(
        feature_type_id=str(uuid4()),
        cell_size_m=100.0,
        metric_crs="EPSG:3857",
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = GridLoader().derive(ctx, {"region": region_upstream})
    assert len(batch.relationships) == len(batch.features)


@pytest.mark.unit
def test_metric_mode_with_canary_islands_crs(tmp_path: Path) -> None:
    """EPSG:5635 (LAEA Europe — Canary Islands) is what legacy uses
    for Las Palmas. Tessellating a small AOI in EPSG:5635 should
    produce ~100 m square cells with the same metric area target."""
    import geopandas as gpd

    # Tiny AOI in Las Palmas (28.13°N, -15.43°W)
    region_4326 = box(-15.435, 28.130, -15.430, 28.135)
    region_upstream = _make_region_upstream(region_4326)
    p = GridLoaderParams(
        feature_type_id=str(uuid4()),
        cell_size_m=100.0,
        metric_crs="EPSG:5635",
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = GridLoader().derive(ctx, {"region": region_upstream})
    assert len(batch.features) > 0

    geoms_4326 = [
        shapely.wkb.loads(bytes.fromhex(f.geometry_wkb_hex)) for f in batch.features
    ]
    gdf = gpd.GeoDataFrame(geometry=geoms_4326, crs="EPSG:4326").to_crs("EPSG:5635")
    median_area = float(sorted(gdf.geometry.area.values)[len(gdf) // 2])
    # In LAEA at this latitude, 100m squares are very accurate.
    assert 9_900 < median_area < 10_100, f"median cell area {median_area:.0f}"


@pytest.mark.unit
def test_degree_mode_still_works_unchanged(tmp_path: Path) -> None:
    """Regression guard: existing ``cell_size_deg`` configs keep
    working unchanged."""
    region_4326 = box(0.0, 0.0, 0.01, 0.01)
    region_upstream = _make_region_upstream(region_4326)
    p = GridLoaderParams(
        feature_type_id=str(uuid4()),
        cell_size_deg=0.001,
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = GridLoader().derive(ctx, {"region": region_upstream})
    # 0.01° / 0.001° = 10×10 = 100 cells exactly.
    assert len(batch.features) == 100


# ---- min_intersection_pct filter ----------------------------------


@pytest.mark.unit
def test_min_intersection_pct_invalid_value_rejected() -> None:
    """Out-of-range thresholds caught at config-load time."""
    with pytest.raises(ValidationError, match="min_intersection_pct"):
        GridLoaderParams(
            feature_type_id=str(uuid4()),
            cell_size_deg=0.001,
            min_intersection_pct=-0.1,
        )
    with pytest.raises(ValidationError, match="min_intersection_pct"):
        GridLoaderParams(
            feature_type_id=str(uuid4()),
            cell_size_deg=0.001,
            min_intersection_pct=1.5,
        )


@pytest.mark.unit
def test_area_intersection_pct_attribute_always_emitted(tmp_path: Path) -> None:
    """Every emitted cell carries `area_intersection_pct` regardless
    of whether the filter is active. Downstream consumers can do
    their own filtering."""
    region_4326 = box(0.0, 0.0, 0.005, 0.005)
    region_upstream = _make_region_upstream(region_4326)
    p = GridLoaderParams(
        feature_type_id=str(uuid4()),
        cell_size_deg=0.001,
        # No min_intersection_pct — keep every cell that touches.
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = GridLoader().derive(ctx, {"region": region_upstream})
    for f in batch.features:
        pct = f.attributes_json["area_intersection_pct"]
        assert 0.0 < pct <= 1.0


@pytest.mark.unit
def test_min_intersection_pct_drops_boundary_cells(tmp_path: Path) -> None:
    """Region is a circle; boundary cells overlap partially. Setting
    ``min_intersection_pct=0.99`` should keep only fully-contained
    interior cells. Reproduces legacy's 10% area-fraction filter
    semantics — just at a tighter threshold for clearer testing."""
    from shapely.geometry import Point

    region_4326 = Point(0.0, 0.0).buffer(0.01)  # ~circular
    region_upstream = _make_region_upstream(region_4326)

    # Without filter: many cells survive
    p_no_filter = GridLoaderParams(
        feature_type_id=str(uuid4()),
        cell_size_deg=0.002,
    )
    ctx = _make_ctx(p_no_filter.model_dump(), tmp_path)
    no_filter_count = len(
        GridLoader().derive(ctx, {"region": region_upstream}).features
    )

    # With filter at 0.99: only fully-contained interior cells
    p_filter = GridLoaderParams(
        feature_type_id=str(uuid4()),
        cell_size_deg=0.002,
        min_intersection_pct=0.99,
    )
    ctx = _make_ctx(p_filter.model_dump(), tmp_path)
    batch = GridLoader().derive(ctx, {"region": region_upstream})

    assert len(batch.features) > 0
    assert len(batch.features) < no_filter_count
    # Every surviving cell must report ≥ 0.99 area-fraction
    for f in batch.features:
        assert f.attributes_json["area_intersection_pct"] >= 0.99
    # Containment edges drop in lockstep with cells
    assert len(batch.relationships) == len(batch.features)


@pytest.mark.unit
def test_min_intersection_pct_legacy_threshold_in_metric_mode(
    tmp_path: Path,
) -> None:
    """Legacy uses 0.1 (10%) — exercise the same threshold in metric
    mode against a circular region."""
    from shapely.geometry import Point

    region_4326 = Point(-15.43, 28.13).buffer(0.005)  # tiny circular AOI
    region_upstream = _make_region_upstream(region_4326)
    p = GridLoaderParams(
        feature_type_id=str(uuid4()),
        cell_size_m=100.0,
        metric_crs="EPSG:5635",
        min_intersection_pct=0.1,  # legacy value
    )
    ctx = _make_ctx(p.model_dump(), tmp_path)
    batch = GridLoader().derive(ctx, {"region": region_upstream})
    for f in batch.features:
        assert f.attributes_json["area_intersection_pct"] >= 0.1
