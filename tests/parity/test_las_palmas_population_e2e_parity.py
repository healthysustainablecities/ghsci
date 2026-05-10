"""M10.6.4 task #112 / #116 — Las Palmas population end-to-end parity.

Chains the full v2 population stack against legacy reference:

    RegionLoader (kind='file' municipal polygon + urban_clip)
        → GridLoader (metric mode, 100m, EPSG:5635, ≥10% area filter)
            → GhsPopLoader (centroid_sample, min_value_threshold=1)

and compares the summed per-cell population to legacy's published
grid-level total (315,122). With ``kind='file'`` (#116) the base
region is the same municipal polygon legacy used (not a bbox), so
the comparison is apples-to-apples.

Slow probe (~30-90s on a laptop): builds ~3-4k cells, samples raster
at each cell centroid, sums.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders.builtins.grid import GridLoader, GridLoaderParams
from ghsci.loaders.builtins.population import GhsPopLoader, GhsPopLoaderParams
from ghsci.loaders.builtins.region import (
    RegionFromFileSpec,
    RegionLoader,
    RegionLoaderParams,
    UrbanClipSpec,
)
from ghsci.loaders.runner import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
)

pytestmark = pytest.mark.parity


_LEGACY_GRID_POP_SUM = 315_122
_LEGACY_GRID_CELL_COUNT = 3_821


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


def _region_to_loader_run_result(
    region_feature_write: Any, ingestion_run_id: IngestionRunId
) -> LoaderRunResult:
    """Wrap RegionLoader's CuratedWriteBatch into a LoaderRunResult
    for downstream loaders' upstreams dict."""
    from datetime import UTC

    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.interfaces.feature import FeatureRow

    feat_row = FeatureRow(
        id=region_feature_write.id or uuid4(),
        feature_type_id=region_feature_write.feature_type_id,
        type_slug=region_feature_write.type_slug,
        source_id=region_feature_write.source_id,
        ingestion_run_id=region_feature_write.ingestion_run_id,
        geometry_wkb_hex=region_feature_write.geometry_wkb_hex,
        name=region_feature_write.name,
        source_record_ref=region_feature_write.source_record_ref,
        attributes_json=region_feature_write.attributes_json,
        valid_from=region_feature_write.valid_from,
        valid_to=None,
        is_current=True,
        created_at=datetime.now(UTC),
    )
    return LoaderRunResult(
        loader_cls=RegionLoader,
        spec=LoaderSpec(
            provider="derived",
            integration_role="region",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": [feat_row]},
    )


def _grid_to_loader_run_result(
    cells: list[Any], ingestion_run_id: IngestionRunId
) -> LoaderRunResult:
    """Wrap GridLoader's cells into a LoaderRunResult readable by
    GhsPopLoader.to_curated. The cells need to be FeatureRow shape
    (with .id), so we promote each FeatureWrite by stamping a UUID."""
    from datetime import UTC

    from ghsci.loaders.decorator import LoaderSpec
    from ghsci.storage.interfaces.feature import FeatureRow

    cell_rows: list[FeatureRow] = []
    for cw in cells:
        cell_rows.append(
            FeatureRow(
                id=cw.id or uuid4(),
                feature_type_id=cw.feature_type_id,
                type_slug=cw.type_slug,
                source_id=cw.source_id,
                ingestion_run_id=cw.ingestion_run_id,
                geometry_wkb_hex=cw.geometry_wkb_hex,
                name=cw.name,
                source_record_ref=cw.source_record_ref,
                attributes_json=cw.attributes_json,
                valid_from=cw.valid_from,
                valid_to=None,
                is_current=True,
                created_at=datetime.now(UTC),
            )
        )
    return LoaderRunResult(
        loader_cls=GridLoader,
        spec=LoaderSpec(
            provider="derived",
            integration_role="grid_cells",
            transformation_steps=["derive"],
            standardized_contract="vector_v1",
        ),
        ingestion_run_id=ingestion_run_id,
        batch=CuratedWriteBatch(),
        applied={"features": cell_rows, "observations": [], "relationships": []},
    )


@pytest.mark.slow
@pytest.mark.xfail(
    reason=(
        "M10.6.4: end-to-end pop total currently +12.76% of legacy "
        "(355,328 vs 315,122); cell count 6,615 vs 3,821. With "
        "kind='file' the +16% bbox-vs-polygon gap closed by ~3 pp; "
        "the residual ~13% is grid-origin alignment: v2's grid "
        "origin is the region's bbox-min in EPSG:5635, while legacy "
        "aligns its grid to the GHS-POP raster's pixel grid (in "
        "Mollweide). Different alignment → different cell positions "
        "→ different centroid samples + different intersection-pct "
        "values per cell. Closing this gap needs a grid_origin / "
        "align_to_raster knob on GridLoader (deferred)."
    ),
    strict=False,
)
def test_full_population_stack_against_legacy_grid_total(
    las_palmas_inputs: Any, tmp_path: Path
) -> None:
    """End-to-end legacy parity: run RegionLoader → GridLoader →
    GhsPopLoader with legacy-reproducing knobs and compare total
    cell-summed population to legacy's 315,122.

    Knobs configured for legacy parity:
    - RegionLoader.kind='file' → legacy municipal-boundary GeoJSON
    - RegionLoader.urban_clip → GHS UCDB Las Palmas polygon
    - GridLoader.cell_size_m=100, metric_crs=EPSG:5635 (LAEA EU)
    - GridLoader.min_intersection_pct=0.1 (legacy threshold)
    - GhsPopLoader.aggregation_method='centroid_sample' (legacy)
    - GhsPopLoader.min_value_threshold=1.0 (pop_min_threshold)

    With ``kind='file'`` the base region is the same municipal
    polygon legacy reads — apples-to-apples comparison. Asserts
    sub-1% from legacy's 315,122 grid total.
    """

    # ---- 1. Region: legacy municipal polygon + urban clip ---------
    region_params = RegionLoaderParams(
        kind="file",
        feature_type_id=str(uuid4()),
        region_file=RegionFromFileSpec(
            polygon_path=str(las_palmas_inputs.region_geojson),
        ),
        urban_clip=UrbanClipSpec(
            polygon_path=str(las_palmas_inputs.urban_region_gpkg),
            where='UC_NM_MN.str.contains("Las Palmas", na=False)',
        ),
    )
    region_ctx = _make_ctx(region_params.model_dump(), tmp_path / "region")
    region_batch = RegionLoader().derive(region_ctx, upstreams={})
    region_upstream = _region_to_loader_run_result(
        region_batch.features[0], region_ctx.ingestion_run_id
    )

    # ---- 2. Grid (metric 100m, EPSG:5635, ≥10% filter) ------------
    grid_params = GridLoaderParams(
        feature_type_id=str(uuid4()),
        cell_size_m=100.0,
        metric_crs="EPSG:5635",
        min_intersection_pct=0.1,
    )
    grid_ctx = _make_ctx(grid_params.model_dump(), tmp_path / "grid")
    grid_batch = GridLoader().derive(grid_ctx, {"region": region_upstream})
    grid_upstream = _grid_to_loader_run_result(
        list(grid_batch.features), grid_ctx.ingestion_run_id
    )
    n_cells = len(grid_batch.features)

    # ---- 3. Population (centroid_sample, threshold=1) -------------
    pop_params = GhsPopLoaderParams(
        source_path=str(las_palmas_inputs.population_raster_tif),
        aggregation_method="centroid_sample",
        min_value_threshold=1.0,
    )
    pop_ctx = _make_ctx(pop_params.model_dump(), tmp_path / "pop")
    pop_ctx.raw_dir.mkdir(parents=True, exist_ok=True)
    pop_ctx.standardized_dir.mkdir(parents=True, exist_ok=True)
    loader = GhsPopLoader()
    raw = loader.fetch_raw(pop_ctx)
    std = loader.standardize(pop_ctx, raw)
    pop_batch = loader.to_curated(pop_ctx, std, {"grid_cells": grid_upstream})

    v2_total = sum(obs.value_numeric for obs in pop_batch.observations)
    diff = v2_total - _LEGACY_GRID_POP_SUM
    diff_pct = abs(diff) / _LEGACY_GRID_POP_SUM * 100.0

    print(
        f"\nv2 cells (post-filter):  {n_cells:>10,}"
        f"\nlegacy cells:            {_LEGACY_GRID_CELL_COUNT:>10,}"
        f"\n"
        f"\nv2 obs (with pop>=1):    {len(pop_batch.observations):>10,}"
        f"\nv2 pop total:            {int(v2_total):>10,}"
        f"\nlegacy pop total:        {_LEGACY_GRID_POP_SUM:>10,}"
        f"\ndiff:                    {int(diff):>+10,}  ({diff_pct:.2f}%)"
    )

    # Pipeline integrity — validates the chain runs end-to-end and
    # produces sensible values (not the zero-output path or the
    # NaN-everywhere path). These don't depend on legacy parity.
    assert n_cells > 1_000, "grid loader produced too few cells"
    assert len(pop_batch.observations) > 1_000, "pop loader emitted too few obs"
    assert v2_total > 100_000, "pop sum suspiciously low — pipeline misconfigured?"

    # End-to-end pop sum within 1% of legacy. Currently fails
    # (xfail) at +16% due to RegionLoader v1's bbox-only limit; the
    # assertion stays live as the goal post for future work (file-
    # based RegionLoader closes most of the gap).
    assert diff_pct < 1.0, (
        f"v2 population diverges from legacy by {diff_pct:.2f}%; "
        f"v2={int(v2_total):,} legacy={_LEGACY_GRID_POP_SUM:,}"
    )
