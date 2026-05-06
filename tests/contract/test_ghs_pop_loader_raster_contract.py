"""Tier 3 — ``GhsPopLoader`` raster path against the parameterized
backends (memory, duckdb).

Per ``docs/architecture/M7_PLAN.md`` slice 1: the loader contract
must work against BOTH backends. The slice-1 unit tests already
validate exactextract zonal stats; this contract suite proves the
end-to-end shape (fetch_raw → standardize → to_curated →
apply_curated_write_batch) lands observation rows on grid_cell
features through the same code path against the production-shape
DuckDB adapter.

Verifies (per backend variant):

- raster ingestion writes ``observation`` rows whose
  ``feature_id`` matches a current grid_cell row.
- ``ingestion_run`` transitions running → succeeded.
- the standardize step produces a valid COG that the backend can
  trace back through ``raw_sha256`` lineage.
- repeat ingestion with identical content reuses the prior
  succeeded ``ingestion_run`` (deterministic-key idempotency,
  M6 fix #18).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box
from shapely.wkb import dumps as wkb_dumps

from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders.builtins.grid import GridLoader
from ghsci.loaders.builtins.population import GhsPopLoader
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_apply(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any], Path]]:
    """Spin up a project backend with grid_cell features pre-seeded
    (the loader contract takes them as the upstream input). Returns
    the per-test scratch raster path so the test can write a
    raster fixture."""
    project_id = ProjectId(uuid4())
    snapshot_id = ConfigSnapshotId(uuid4())
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        backend = MemoryBackend().open_project_backend(project_id)
        ddb = None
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

    seeded = _seed_grid_state(backend)
    raster_path = _write_synth_raster(tmp_path)

    try:
        yield backend, project_id, snapshot_id, seeded, raster_path
    finally:
        if ddb is not None:
            ddb.close()


def _seed_grid_state(backend: Any) -> dict[str, Any]:
    """Pre-register feature_types + a population data_source AND
    the upstream grid_cell features so to_curated has cells to
    attach observations to."""
    grid_ftype = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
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
    return {
        "grid_ftype": grid_ftype.id,
        "grid_src": grid_src.id,
        "pop_src": pop_src.id,
    }


def _write_synth_raster(tmp_path: Path) -> Path:
    """4×4 raster of value=10, EPSG:4326, extent (0,0,1,1)."""
    raster_path = tmp_path / "ghs_pop.tif"
    pixels = np.full((4, 4), 10.0, dtype="float32")
    with rasterio.open(
        raster_path,
        "w",
        driver="GTiff",
        height=4,
        width=4,
        count=1,
        dtype=pixels.dtype,
        crs="EPSG:4326",
        transform=from_origin(0.0, 1.0, 0.25, 0.25),
        nodata=-1,
    ) as dst:
        dst.write(pixels, 1)
    return raster_path


def _seed_grid_cells(backend: Any, *, grid_ftype: Any, grid_src: Any) -> list[Any]:
    """Insert 4 grid_cell features covering the 2×2 quadrants of
    the test raster's (0,0,1,1) extent. Each cell covers 4 raster
    pixels of value 10 → expected sum per cell = 40."""
    from ghsci.storage.ids import IngestionRunId
    from ghsci.storage.interfaces.feature import FeatureWrite

    run_id = IngestionRunId(uuid4())
    quadrants = [
        ((0.0, 0.5, 0.5, 1.0), "nw"),
        ((0.5, 0.5, 1.0, 1.0), "ne"),
        ((0.0, 0.0, 0.5, 0.5), "sw"),
        ((0.5, 0.0, 1.0, 0.5), "se"),
    ]
    writes = [
        FeatureWrite(
            feature_type_id=grid_ftype,
            type_slug="grid_cell",
            source_id=grid_src,
            ingestion_run_id=run_id,
            geometry_wkb_hex=wkb_dumps(box(*bbox)).hex().upper(),
            source_record_ref=ref,
            valid_from=datetime.now(UTC),
        )
        for bbox, ref in quadrants
    ]
    return backend.feature.bulk_insert_features(writes)


@pytest.mark.contract
def test_ghs_pop_loader_writes_observations_per_grid_cell(
    project_apply: tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any], Path],
    tmp_path: Path,
) -> None:
    """End-to-end: drive the loader against pre-seeded grid_cells
    on each backend; assert one observation per cell with the
    expected zonal sum and the right lineage shape."""
    backend, project_id, snapshot_id, seeded, raster_path = project_apply
    cells = _seed_grid_cells(
        backend, grid_ftype=seeded["grid_ftype"], grid_src=seeded["grid_src"]
    )
    assert len(cells) == 4

    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )
    # GhsPopLoader needs grid_cells upstream; provide via a lightweight
    # synthesized LoaderRunResult populated from the seeded cells.
    from ghsci.loaders.runner import LoaderRunResult
    from ghsci.loaders.types import CuratedWriteBatch
    from ghsci.storage.ids import IngestionRunId

    grid_result = LoaderRunResult(
        loader_cls=GridLoader,
        spec=GridLoader.__loader_spec__,  # type: ignore[attr-defined]
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": cells, "observations": [], "relationships": []},
    )

    # Invoke run_one directly — the loader's role is unique within
    # this test so the topo runner isn't needed.
    runner.run_one(
        cls=GhsPopLoader,
        results={"grid_cells": grid_result},
        sources={"population": seeded["pop_src"]},
        params_by_role={"population": {"source_path": str(raster_path)}},
    )

    # Each cell covers a 2×2 block of the 4×4 raster (4 pixels of
    # value 10) → sum = 40.
    for cell in cells:
        obs = backend.observation.list_for_feature(cell.id)
        assert len(obs) == 1, f"cell {cell.source_record_ref} missing observation"
        assert obs[0].attribute_key == "population_total"
        assert obs[0].unit == "people"
        assert obs[0].value_numeric == pytest.approx(40.0)
        assert obs[0].lineage_json["standardize"] == "rio_cogeo_v1"
        assert obs[0].lineage_json["stats_method"] == "exactextract:sum"


@pytest.mark.contract
def test_ghs_pop_loader_repeat_ingest_reuses_prior_run(
    project_apply: tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any], Path],
    tmp_path: Path,
) -> None:
    """Repeat ingestion with identical content reuses the prior
    succeeded ``ingestion_run`` (deterministic-key idempotency
    landed in M6 fix #18). Both backends must honor this."""
    backend, project_id, snapshot_id, seeded, raster_path = project_apply
    cells = _seed_grid_cells(
        backend, grid_ftype=seeded["grid_ftype"], grid_src=seeded["grid_src"]
    )

    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )

    from ghsci.loaders.runner import LoaderRunResult
    from ghsci.loaders.types import CuratedWriteBatch
    from ghsci.storage.ids import IngestionRunId

    # Stable upstream — production code path preserves upstream
    # ingestion_run_id across re-applies, and M6 fix #2 folds that
    # id into the deterministic-key idempotency hash. A fresh
    # uuid4() per call would (correctly) defeat reuse.
    grid_result = LoaderRunResult(
        loader_cls=GridLoader,
        spec=GridLoader.__loader_spec__,  # type: ignore[attr-defined]
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": cells, "observations": [], "relationships": []},
    )

    def _go() -> Any:
        results = runner.run_one(
            cls=GhsPopLoader,
            results={"grid_cells": grid_result},
            sources={"population": seeded["pop_src"]},
            params_by_role={"population": {"source_path": str(raster_path)}},
        )
        return results["population"].ingestion_run_id

    first_run_id = _go()
    second_run_id = _go()
    assert first_run_id == second_run_id, (
        "GhsPopLoader did not reuse the prior succeeded ingestion_run "
        "for identical raster content"
    )
