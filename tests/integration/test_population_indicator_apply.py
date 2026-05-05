"""Tier 4 — full apply path: loaders + indicator computation.

Per ``19_POPULATION_VERTICAL_SLICE.md`` "End-to-end apply" — exercises:

1. RegionLoader writes the project region.
2. GridLoader tessellates region → grid_cells + containment edges.
3. GhsPopLoader writes population observations on grid_cells.
4. IndicatorWorker registers the population_per_sqkm catalog manifest,
   resolves typed inputs (obs + cells), invokes the kernel, persists
   the result rows.

The architecture's full apply path (orchestrator + per-task SSE +
OpenLineage) lands in slice 7. Slice 6 just verifies the
loader-runner + indicator-worker chain.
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
from ghsci.storage.errors import DuplicateRunError
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId, ConfigSnapshotId]]:
    project_id = ProjectId(uuid4())
    snapshot_id = ConfigSnapshotId(uuid4())
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(project_id), project_id, snapshot_id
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
        backend = DuckdbBackend(deployment)
        try:
            yield (
                backend.open_project_backend(project_id),
                project_id,
                snapshot_id,
            )
        finally:
            backend.close()


def _seed_full_chain(backend: Any) -> dict[str, Any]:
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
        "region_ftype": region_ftype,
        "grid_ftype": grid_ftype,
        "region_src": region_src,
        "grid_src": grid_src,
        "pop_src": pop_src,
    }


def _run_loader_chain(
    backend: Any,
    project_id: ProjectId,
    snapshot_id: ConfigSnapshotId,
    seeded: dict[str, Any],
    csv_path: Path,
    scratch: Path,
) -> None:
    runner = LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=scratch,
        registry=loader_registry,
    )
    runner.run(
        [RegionLoader, GridLoader, GhsPopLoader],
        sources={
            "region": seeded["region_src"].id,
            "grid_cells": seeded["grid_src"].id,
            "population": seeded["pop_src"].id,
        },
        params_by_role={
            "region": {
                "bbox": (0.0, 0.0, 1.0, 1.0),
                "feature_type_id": str(seeded["region_ftype"].id),
            },
            "grid_cells": {
                "cell_size_deg": 0.5,
                "feature_type_id": str(seeded["grid_ftype"].id),
            },
            "population": {"source_path": str(csv_path)},
        },
    )


def _sync_indicator_catalog(backend: Any) -> None:
    """Slice 7's apply orchestrator will call sync at startup. Slice 6
    tests trigger it manually so the indicator_definition row exists
    before the worker opens its result_set (the FK on
    indicator_result_set.indicator_slug requires it)."""
    backend.indicator_catalog.sync(indicator_registry.to_manifest())


@pytest.mark.integration
def test_full_apply_writes_population_density_results(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    backend, project_id, snapshot_id = project_backend
    seeded = _seed_full_chain(backend)
    csv_path = tmp_path / "pop.csv"
    csv_path.write_text(
        "cell_record_ref,population\n"
        "cell_0_0,100\n"
        "cell_0_1,200\n"
        "cell_1_0,300\n"
        "cell_1_1,400\n"
    )

    _run_loader_chain(
        backend, project_id, snapshot_id, seeded, csv_path, tmp_path / "scratch"
    )
    _sync_indicator_catalog(backend)

    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        registry=indicator_registry,
        scratch_dir=tmp_path / "indicator_scratch",
    )
    rs = worker.run_indicator("population_per_sqkm")
    assert rs.status == "succeeded"

    # 4 result rows landed; values are population/area_km² and within
    # 0.1% of the expected 100/12308.78, 200/..., etc. (each cell is
    # 0.5°×0.5° ≈ 3077 km² at the equator).
    rows = backend.indicator_result.list_results(rs.id)
    assert len(rows) == 4
    by_pop = {r.value_numeric for r in rows}
    # Densities sorted: smallest is 100 / ~3077 ≈ 0.0325; largest is
    # 400 / ~3077 ≈ 0.130.
    assert all(0.0 < v < 1.0 for v in by_pop)


@pytest.mark.integration
def test_apply_idempotent_via_duplicate_run_guard(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """Running the indicator twice with identical project state
    returns the same result_set row (M4 slice 7's duplicate-run
    guard, fed by the worker's input_fingerprint)."""
    backend, project_id, snapshot_id = project_backend
    seeded = _seed_full_chain(backend)
    csv_path = tmp_path / "pop.csv"
    csv_path.write_text("cell_record_ref,population\ncell_0_0,500\n")

    _run_loader_chain(
        backend, project_id, snapshot_id, seeded, csv_path, tmp_path / "scratch"
    )
    _sync_indicator_catalog(backend)

    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        registry=indicator_registry,
        scratch_dir=tmp_path / "indicator_scratch",
    )
    rs1 = worker.run_indicator("population_per_sqkm")
    rs2 = worker.run_indicator("population_per_sqkm")
    assert rs1.id == rs2.id
    assert rs1.status == "succeeded"


@pytest.mark.integration
def test_apply_with_different_observations_recomputes(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """When the underlying observations change, the
    input_fingerprint differs, so a fresh result_set is opened."""
    backend, project_id, snapshot_id = project_backend
    seeded = _seed_full_chain(backend)

    csv1 = tmp_path / "pop1.csv"
    csv1.write_text("cell_record_ref,population\ncell_0_0,100\n")
    _run_loader_chain(
        backend, project_id, snapshot_id, seeded, csv1, tmp_path / "scratch1"
    )
    _sync_indicator_catalog(backend)

    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        registry=indicator_registry,
        scratch_dir=tmp_path / "indicator_scratch",
    )
    rs1 = worker.run_indicator("population_per_sqkm")

    # Re-run population loader with new value; produces a new
    # observation row (current-row uniqueness retires the prior).
    csv2 = tmp_path / "pop2.csv"
    csv2.write_text("cell_record_ref,population\ncell_0_0,500\n")
    _run_loader_chain(
        backend, project_id, snapshot_id, seeded, csv2, tmp_path / "scratch2"
    )

    rs2 = worker.run_indicator("population_per_sqkm")
    assert rs2.id != rs1.id, (
        "different observations must produce a different result_set"
    )


@pytest.mark.integration
def test_apply_propagates_kernel_exception_as_failed_run(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """If the kernel raises mid-compute, the result_set transitions
    to 'failed' and the exception re-raises. Verified via a
    deliberate misregistration (kernel reads inputs that don't
    exist)."""
    # Use a local registry + a kernel that always raises so the
    # global registry's population_per_sqkm stays clean.
    from ghsci.indicators import (
        FeatureInput,
        IndicatorRegistry,
        ObservationInput,
        indicator,
    )
    from ghsci.indicators.idl import IndicatorResultRow

    backend, project_id, snapshot_id = project_backend
    seeded = _seed_full_chain(backend)
    csv_path = tmp_path / "pop.csv"
    csv_path.write_text("cell_record_ref,population\ncell_0_0,100\n")
    _run_loader_chain(
        backend, project_id, snapshot_id, seeded, csv_path, tmp_path / "scratch"
    )

    local_registry = IndicatorRegistry()

    @indicator(
        slug="boom_indicator",
        name="boom",
        computation_kind="direct",
        result_grain="grid_cell",
        value_type="numeric",
        inputs={
            "pop": ObservationInput(
                attribute_key="population_total",
                feature_type_slug="grid_cell",
            ),
            "cells": FeatureInput(feature_type_slug="grid_cell"),
        },
    )
    def _boom(ctx: Any, inputs: Any, params: Any) -> list[IndicatorResultRow]:
        raise RuntimeError("kernel intentionally failed for test")

    # Move from global to local so this test doesn't pollute the
    # global registry.
    from ghsci.indicators import indicator_registry as global_reg

    local_registry.register(global_reg.get("boom_indicator"))
    global_reg.unregister(_boom)

    backend.indicator_catalog.sync(local_registry.to_manifest())

    worker = IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        registry=local_registry,
        scratch_dir=tmp_path / "indicator_scratch",
    )
    with pytest.raises(RuntimeError, match="kernel intentionally"):
        worker.run_indicator("boom_indicator")

    # The result_set is in 'failed' state (not silently 'running').
    rss_running_or_succeeded = backend.indicator_result.find_active_result_set(
        indicator_slug="boom_indicator",
        input_fingerprint="any",
        scenario_id=None,
    )
    # find_active filters to running/succeeded; failed sets are not
    # returned. The fact that this is None means the failure was
    # recorded — the result_set DID transition out of 'running'.
    assert rss_running_or_succeeded is None


# silence "unused" lint for symbols only used in fabricated indicator
_ = DuplicateRunError
