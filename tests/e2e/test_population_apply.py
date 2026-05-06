"""Tier 5 marquee test — M5 acceptance gate.

Per ``19_POPULATION_VERTICAL_SLICE.md`` "Verification by Phase 6":
the architecture has 23 verifiable claims for the population
vertical slice. M5 ships every claim that's testable without M6's
orchestration API surface (``POST /apply``, SSE, cancellation,
resume); the M6-dependent claims are tracked in
``docs/architecture/M5_ACCEPTANCE.md`` and skipped here with
explicit pytest reasons.

This test is the **end-to-end shape check**: a city-scale-style
project apply runs the full Region → Grid → GhsPop → indicator
chain, verifies persistence + lineage + reuse semantics. Memory
backend variant proves the chain works without DuckDB; DuckDB
backend variant proves the production path.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import IndicatorWorker, indicator_registry
from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders.builtins.grid import GridLoader
from ghsci.loaders.builtins.population import GhsPopLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_apply(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any], Path]]:
    project_id = ProjectId(uuid4())
    snapshot_id = ConfigSnapshotId(uuid4())
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        backend = MemoryBackend().open_project_backend(project_id)
    else:
        from ghsci.settings import DeploymentConfig
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        ddb = DuckdbBackend(deployment)
        backend = ddb.open_project_backend(project_id)

    seeded = _seed_project_state(backend)
    csv = _write_population_csv(tmp_path)

    try:
        yield backend, project_id, snapshot_id, seeded, csv
    finally:
        if request.param == "duckdb":
            ddb.close()


def _seed_project_state(backend: Any) -> dict[str, Any]:
    """Pre-register feature_types + data_sources. v1's apply path
    leaves these as preconditions; M6's orchestrator will fold them
    into the snapshot-resolution step."""
    region_ftype = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    grid_ftype = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    )
    region_src = backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="custom",
        storage_type="vector",
        integration_role="urban_region",
        loader="region",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    grid_src = backend.source_catalog.register_or_get_source(
        slot_name="grid_cells",
        provider="derived",
        storage_type="vector",
        integration_role="custom",
        loader="grid",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    pop_src = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="ghs_pop",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "GHS-POP",
            "attribution": "© JRC",
            "license": "CC-BY-4.0",
            "citations": ["x"],
        },
    )
    return {
        "region_ftype": region_ftype.id,
        "grid_ftype": grid_ftype.id,
        "region_src": region_src.id,
        "grid_src": grid_src.id,
        "pop_src": pop_src.id,
    }


def _write_population_csv(tmp_path: Path) -> Path:
    csv = tmp_path / "pop.csv"
    csv.write_text(
        "cell_record_ref,population\n"
        "cell_0_0,1000\n"
        "cell_0_1,2000\n"
        "cell_1_0,3000\n"
        "cell_1_1,4000\n"
    )
    return csv


def _run_full_apply(
    backend: Any,
    project_id: ProjectId,
    snapshot_id: ConfigSnapshotId,
    seeded: dict[str, Any],
    csv: Path,
    tmp_path: Path,
) -> tuple[dict[str, Any], Any]:
    """Run loaders + sync catalog + run indicator. Returns
    (loader_results, indicator_result_set)."""
    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )
    loader_results = runner.run(
        [RegionLoader, GridLoader, GhsPopLoader],
        sources={
            "region": seeded["region_src"],
            "grid_cells": seeded["grid_src"],
            "population": seeded["pop_src"],
        },
        params_by_role={
            "region": {
                "bbox": (0.0, 0.0, 1.0, 1.0),
                "feature_type_id": str(seeded["region_ftype"]),
            },
            "grid_cells": {
                "cell_size_deg": 0.5,
                "feature_type_id": str(seeded["grid_ftype"]),
            },
            "population": {"source_path": str(csv)},
        },
    )
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        registry=indicator_registry,
        scratch_dir=tmp_path / "indicator_scratch",
    )
    rs = worker.run_indicator("population_per_sqkm")
    return loader_results, rs


# ---- Marquee ----------------------------------------------------


@pytest.mark.e2e
def test_population_apply_end_to_end(
    project_apply: tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any], Path],
    tmp_path: Path,
) -> None:
    """The marquee scenario — every claim that's testable without
    M6's API surface, asserted in one place."""
    backend, project_id, snapshot_id, seeded, csv = project_apply
    loader_results, rs = _run_full_apply(
        backend, project_id, snapshot_id, seeded, csv, tmp_path
    )

    # Claim: Pure derivation loader (RegionLoader, GridLoader) and
    # multi-step external loader (GhsPopLoader) all succeed.
    assert {"region", "grid_cells", "population"} == set(loader_results.keys())

    # Claim: CuratedWriteBatch with relationships landed.
    region_features = backend.feature.list_current_features(feature_type_slug="region")
    grid_features = backend.feature.list_current_features(feature_type_slug="grid_cell")
    assert len(region_features) == 1
    assert len(grid_features) == 4

    [region] = region_features
    descendants = backend.feature_relationship.list_descendants_of(
        region.id, relationship_kind="spatial_containment"
    )
    assert len(descendants) == 4

    # Claim: per-cell population observation lands.
    for cell in grid_features:
        obs = backend.observation.list_for_feature(cell.id)
        assert len(obs) == 1
        assert obs[0].attribute_key == "population_total"

    # Claim: Indicator runs to succeeded status with one row per cell.
    assert rs.status == "succeeded"
    rows = backend.indicator_result.list_results(rs.id)
    assert len(rows) == 4
    assert all(r.value_numeric is not None and r.value_numeric > 0 for r in rows)

    # Claim: Duplicate-run guard reuses (same project state →
    # same fingerprint → same result_set id).
    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        registry=indicator_registry,
        scratch_dir=tmp_path / "indicator_scratch",
    )
    rs2 = worker.run_indicator("population_per_sqkm")
    assert rs2.id == rs.id


@pytest.mark.e2e
def test_apply_re_run_after_observation_change_recomputes(
    project_apply: tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any], Path],
    tmp_path: Path,
) -> None:
    """Claim: re-applying after observations change produces a
    different fingerprint → different result_set id (the lineage-
    aware fingerprint catches the upstream change)."""
    backend, project_id, snapshot_id, seeded, csv = project_apply
    _, rs1 = _run_full_apply(backend, project_id, snapshot_id, seeded, csv, tmp_path)

    # Rewrite CSV with new values + re-run. New observations get
    # new ingestion_run_ids, so the fingerprint differs.
    csv.write_text(
        "cell_record_ref,population\n"
        "cell_0_0,9999\n"
        "cell_0_1,9999\n"
        "cell_1_0,9999\n"
        "cell_1_1,9999\n"
    )
    _, rs2 = _run_full_apply(
        backend, project_id, snapshot_id, seeded, csv, tmp_path / "rerun"
    )
    assert rs2.id != rs1.id


# ---- M6-dependent claims (tracked but skipped with explicit reasons) ----


@pytest.mark.e2e
def test_apply_via_http_returns_run_id() -> None:
    pytest.skip(
        "POST /api/v1/projects/{id}/apply is M6 territory (Orchestration "
        "Cutover); slice 7 ships the underlying chain. See "
        "docs/architecture/M5_ACCEPTANCE.md."
    )


@pytest.mark.e2e
def test_apply_emits_sse_events() -> None:
    pytest.skip(
        "SSE event stream is M6 territory; the runner runs synchronously "
        "in-process for v1. See docs/architecture/M5_ACCEPTANCE.md."
    )


@pytest.mark.e2e
def test_apply_cancellation_drill() -> None:
    pytest.skip(
        "Cancellation is M6 territory (one of the architecture's 5 "
        "mandatory orchestration drills). See M5_ACCEPTANCE.md."
    )


@pytest.mark.e2e
def test_apply_resume_after_kill_drill() -> None:
    pytest.skip("Resume after kill -9 mid-apply is M6 territory. See M5_ACCEPTANCE.md.")


@pytest.mark.e2e
def test_openlineage_emission() -> None:
    pytest.skip(
        "OpenLineage emission is M6 territory; the runner doesn't emit "
        "events in v1. See M5_ACCEPTANCE.md."
    )


@pytest.mark.e2e
def test_real_ghs_pop_raster_path(
    project_apply: tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any], Path],
    tmp_path: Path,
) -> None:
    """M7 slice 1 — replace the CSV input with a synthetic GeoTIFF
    and run the full Region → Grid → GhsPop → indicator chain.
    Asserts the loader contract (fetch_raw / standardize / to_curated)
    swaps under the same DAG without changing observation shape."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    backend, project_id, snapshot_id, seeded, _csv = project_apply

    # Synthesize a 10x10 raster covering the project's (0,0,1,1)
    # bbox at 0.1° pixels. Cell size is 0.5° (per _run_full_apply
    # below), so each grid cell contains 5x5=25 raster pixels.
    # Pixel value = 100 → each cell sum = 100*25 = 2500.
    raster_path = tmp_path / "ghs_pop.tif"
    pixels = np.full((10, 10), 100.0, dtype="float32")
    with rasterio.open(
        raster_path,
        "w",
        driver="GTiff",
        height=10,
        width=10,
        count=1,
        dtype=pixels.dtype,
        crs="EPSG:4326",
        transform=from_origin(0.0, 1.0, 0.1, 0.1),
        nodata=-1,
    ) as dst:
        dst.write(pixels, 1)

    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )
    runner.run(
        [RegionLoader, GridLoader, GhsPopLoader],
        sources={
            "region": seeded["region_src"],
            "grid_cells": seeded["grid_src"],
            "population": seeded["pop_src"],
        },
        params_by_role={
            "region": {
                "bbox": (0.0, 0.0, 1.0, 1.0),
                "feature_type_id": str(seeded["region_ftype"]),
            },
            "grid_cells": {
                "cell_size_deg": 0.5,
                "feature_type_id": str(seeded["grid_ftype"]),
            },
            "population": {"source_path": str(raster_path)},
        },
    )

    grid_features = backend.feature.list_current_features(feature_type_slug="grid_cell")
    assert len(grid_features) == 4
    for cell in grid_features:
        obs = backend.observation.list_for_feature(cell.id)
        assert len(obs) == 1, f"cell {cell.source_record_ref} missing observation"
        assert obs[0].attribute_key == "population_total"
        # Each cell covers 25 pixels of value 100 = 2500.
        assert obs[0].value_numeric == pytest.approx(2500.0)
        # Lineage records the standardize/stats method swap.
        assert obs[0].lineage_json["standardize"] == "rio_cogeo_v1"
        assert obs[0].lineage_json["stats_method"] == "exactextract:sum"


@pytest.mark.e2e
def test_performance_budget_city_scale() -> None:
    pytest.skip(
        "Performance budgets at city-scale workloads are M7 territory "
        "(after the real raster path lands). See M5_ACCEPTANCE.md."
    )
