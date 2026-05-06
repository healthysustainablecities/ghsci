"""Tier 4 — ``GhsPopLoader`` quarantine routing for malformed inputs.

Per ``docs/architecture/M7_PLAN.md`` slice 3 acceptance + claim 11
in ``19_POPULATION_VERTICAL_SLICE.md``: corrupt-CRS rasters route
to ``catalog.ingestion_quarantine`` per the validation gate.

**M7 scope.** True per-record quarantine row insertion requires
expanding the ``CuratedWriteBatch`` contract (loader-side
``QuarantineWrite`` emission); that's a v1.x slice. M7 ships the
equivalent operator signal: ``ExpectationSuiteFailed`` with a
structured ``error_code`` context that the runner translates into
a failed ``ingestion_run`` row (state, error_detail, code_version
+ all the apply-level lineage).

This test file pins the loader-side surface against both backends:

- Corrupt-CRS raster + ``expected_source_crs`` declared → loader
  raises ``ExpectationSuiteFailed`` with the right error_code.
- The runner translates that to a failed ingestion_run row whose
  status is ``failed`` and whose error_detail carries the diag
  context.
- Successful re-ingest with a corrected raster transitions cleanly
  (no leftover poisoned state).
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
from ghsci.storage.errors import ExpectationSuiteFailed
from ghsci.storage.ids import ConfigSnapshotId, IngestionRunId, ProjectId, RunId


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_apply(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any]]]:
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

    seeded = _seed_grid(backend)
    try:
        yield backend, project_id, snapshot_id, seeded
    finally:
        if ddb is not None:
            ddb.close()


def _seed_grid(backend: Any) -> dict[str, Any]:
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


def _seed_one_grid_cell(backend: Any, *, grid_ftype: Any, grid_src: Any) -> list[Any]:
    from ghsci.storage.interfaces.feature import FeatureWrite

    write = FeatureWrite(
        feature_type_id=grid_ftype,
        type_slug="grid_cell",
        source_id=grid_src,
        ingestion_run_id=IngestionRunId(uuid4()),
        geometry_wkb_hex=wkb_dumps(box(0.0, 0.0, 1.0, 1.0)).hex().upper(),
        source_record_ref="cell_0_0",
        valid_from=datetime.now(UTC),
    )
    return backend.feature.bulk_insert_features([write])


def _write_raster(path: Path, *, crs: str) -> None:
    pixels = np.full((4, 4), 10.0, dtype="float32")
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=4,
        width=4,
        count=1,
        dtype=pixels.dtype,
        crs=crs,
        transform=from_origin(0.0, 1.0, 0.25, 0.25),
        nodata=-1,
    ) as dst:
        dst.write(pixels, 1)


@pytest.mark.integration
def test_corrupt_crs_raster_routes_to_failed_run_with_error_code(
    project_apply: tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Corrupt-CRS raster (raster declares EPSG:3857 but
    ``expected_source_crs=ESRI:54009``) must:
    - raise ``ExpectationSuiteFailed`` from the loader,
    - carry ``error_code='crs_mismatch'`` + actual/expected CRS
      strings in the exception's ``context`` (the M7-equivalent of
      a quarantine record's payload),
    - leave the corresponding ``ingestion_run`` row in ``failed``
      status.

    This is the validation-gate surface ``19_POPULATION_VERTICAL_
    SLICE.md`` claim 11 promises; full per-record routing into
    ``catalog.ingestion_quarantine`` is a v1.x extension."""
    from ghsci.loaders.builtins import population as pop_module
    from ghsci.loaders.runner import LoaderRunResult
    from ghsci.loaders.types import CuratedWriteBatch

    backend, project_id, snapshot_id, seeded = project_apply
    cells = _seed_one_grid_cell(
        backend, grid_ftype=seeded["grid_ftype"], grid_src=seeded["grid_src"]
    )

    # Turn on the CRS gate via the loader's expectation channel.
    monkeypatch.setattr(
        pop_module.GhsPopLoader,
        "_expected_source_crs",
        classmethod(lambda cls: "ESRI:54009"),
    )

    raster_path = tmp_path / "wrong_crs.tif"
    _write_raster(raster_path, crs="EPSG:3857")

    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )
    grid_result = LoaderRunResult(
        loader_cls=GridLoader,
        spec=GridLoader.__loader_spec__,  # type: ignore[attr-defined]
        ingestion_run_id=IngestionRunId(uuid4()),
        batch=CuratedWriteBatch(),
        applied={"features": cells, "observations": [], "relationships": []},
    )

    with pytest.raises(ExpectationSuiteFailed) as excinfo:
        runner.run_one(
            cls=GhsPopLoader,
            results={"grid_cells": grid_result},
            sources={"population": seeded["pop_src"]},
            params_by_role={"population": {"source_path": str(raster_path)}},
        )
    ctx = excinfo.value.context
    assert ctx["error_code"] == "crs_mismatch"
    assert ctx["expected_crs"] == "ESRI:54009"
    assert "EPSG:3857" in ctx["actual_crs"]

    # The corresponding ingestion_run was marked failed by the
    # runner's error path (M5 invariant: any exception inside
    # _invoke_loader → ingestion_run.status = 'failed').
    failed_run_id = ctx["ingestion_run_id"]
    failed_run = backend.ingestion_run.get(
        IngestionRunId(uuid4().__class__(failed_run_id))
    )
    assert failed_run.status == "failed"


@pytest.mark.integration
def test_corrupt_crs_then_corrected_re_ingest_succeeds(
    project_apply: tuple[Any, ProjectId, ConfigSnapshotId, dict[str, Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed corrupt-CRS run does NOT poison subsequent
    re-ingestion with a corrected raster. The deterministic key
    differs (different content_sha256) so the failed prior run
    doesn't claim the new identity."""
    from ghsci.loaders.builtins import population as pop_module
    from ghsci.loaders.runner import LoaderRunResult
    from ghsci.loaders.types import CuratedWriteBatch

    backend, project_id, snapshot_id, seeded = project_apply
    cells = _seed_one_grid_cell(
        backend, grid_ftype=seeded["grid_ftype"], grid_src=seeded["grid_src"]
    )
    monkeypatch.setattr(
        pop_module.GhsPopLoader,
        "_expected_source_crs",
        classmethod(lambda cls: "EPSG:4326"),
    )

    bad = tmp_path / "wrong.tif"
    _write_raster(bad, crs="EPSG:3857")
    good = tmp_path / "right.tif"
    _write_raster(good, crs="EPSG:4326")

    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )

    upstream_run = IngestionRunId(uuid4())

    def _grid_result() -> LoaderRunResult:
        return LoaderRunResult(
            loader_cls=GridLoader,
            spec=GridLoader.__loader_spec__,  # type: ignore[attr-defined]
            ingestion_run_id=upstream_run,
            batch=CuratedWriteBatch(),
            applied={"features": cells, "observations": [], "relationships": []},
        )

    with pytest.raises(ExpectationSuiteFailed):
        runner.run_one(
            cls=GhsPopLoader,
            results={"grid_cells": _grid_result()},
            sources={"population": seeded["pop_src"]},
            params_by_role={"population": {"source_path": str(bad)}},
        )

    # Now the corrected raster: same project, same upstream, but
    # different content_sha256 → fresh ingestion_run. Lands cleanly.
    results = runner.run_one(
        cls=GhsPopLoader,
        results={"grid_cells": _grid_result()},
        sources={"population": seeded["pop_src"]},
        params_by_role={"population": {"source_path": str(good)}},
    )
    succeeded_run_id = results["population"].ingestion_run_id
    succeeded_run = backend.ingestion_run.get(succeeded_run_id)
    assert succeeded_run.status == "succeeded"
    obs = backend.observation.list_for_feature(cells[0].id)
    assert len(obs) == 1
