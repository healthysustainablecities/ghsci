"""Tier 4 — GridLoader end-to-end through LoaderRunner.

Per ``19_POPULATION_VERTICAL_SLICE.md`` "Curated features": grid
cells are the spatial unit population observations attach to. This
test runs RegionLoader → GridLoader as a chained derivation and
verifies the slice-2 atomic-batch claim end-to-end (cells +
spatial_containment relationships in one transaction).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders.builtins.grid import GridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.loaders.registry import LoaderRegistryError
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(project_id), project_id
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
            yield backend.open_project_backend(project_id), project_id
        finally:
            backend.close()


def _seed(backend: Any) -> tuple[Any, Any, Any, Any]:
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
        integration_role="region",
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
    return region_ftype, region_src, grid_ftype, grid_src


def _build_runner(backend: Any, project_id: ProjectId, tmp_path: Path) -> LoaderRunner:
    return LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )


@pytest.mark.integration
def test_grid_loader_writes_cells_and_containment(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """A 2×2 grid over a unit-square region produces 4 cells and 4
    containment edges; the runner applies them atomically."""
    backend, project_id = project_backend
    region_ftype, region_src, grid_ftype, grid_src = _seed(backend)

    runner = _build_runner(backend, project_id, tmp_path)
    runner.run(
        [RegionLoader, GridLoader],
        sources={"region": region_src.id, "grid_cells": grid_src.id},
        params_by_role={
            "region": {
                "bounds": {"bbox": (0.0, 0.0, 1.0, 1.0)},
                "feature_type_id": str(region_ftype.id),
                # buffer off → a single (analysis) region; this suite tests the
                # grid loader, not the buffered acquisition region that
                # RegionLoader also emits when buffer_m > 0.
                "buffer_m": 0.0,
            },
            "grid_cells": {
                "cell_size_deg": 0.5,
                "feature_type_id": str(grid_ftype.id),
            },
        },
    )

    region_features = backend.feature.list_current_features(feature_type_slug="region")
    grid_features = backend.feature.list_current_features(feature_type_slug="grid_cell")
    assert len(region_features) == 1
    assert len(grid_features) == 4

    # Containment edges: each grid_cell has exactly one parent (the
    # region). list_parent_of returns the direct parent.
    region = region_features[0]
    for cell in grid_features:
        parent = backend.feature_relationship.list_parent_of(
            cell.id, relationship_kind="spatial_containment"
        )
        assert parent is not None
        assert parent.parent_feature_id == region.id


@pytest.mark.integration
def test_grid_loader_closure_populated(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """The slice-5 closure-table maintenance algorithm must populate
    transitive descendants when GridLoader writes containment edges
    (region → grid_cell)."""
    backend, project_id = project_backend
    region_ftype, region_src, grid_ftype, grid_src = _seed(backend)

    runner = _build_runner(backend, project_id, tmp_path)
    runner.run(
        [RegionLoader, GridLoader],
        sources={"region": region_src.id, "grid_cells": grid_src.id},
        params_by_role={
            "region": {
                "bounds": {"bbox": (0.0, 0.0, 1.0, 1.0)},
                "feature_type_id": str(region_ftype.id),
                # buffer off → a single (analysis) region; this suite tests the
                # grid loader, not the buffered acquisition region that
                # RegionLoader also emits when buffer_m > 0.
                "buffer_m": 0.0,
            },
            "grid_cells": {
                "cell_size_deg": 0.5,
                "feature_type_id": str(grid_ftype.id),
            },
        },
    )

    [region_feat] = backend.feature.list_current_features(feature_type_slug="region")
    descendants = backend.feature_relationship.list_descendants_of(
        region_feat.id, relationship_kind="spatial_containment"
    )
    # All 4 grid_cells are direct descendants of the region.
    assert len(descendants) == 4


@pytest.mark.integration
def test_grid_loader_reapply_with_new_size_retires_prior_cells(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Re-running with a different cell_size_deg retires the prior
    cells (current-row uniqueness on (feature_type_id, source_id,
    source_record_ref)). The new run produces cells with different
    record refs (cell_size influences index ranges), so first run's
    cell_0_0..cell_1_1 stay retired and second run's cell_0_0..cell_3_3
    become current."""
    backend, project_id = project_backend
    region_ftype, region_src, grid_ftype, grid_src = _seed(backend)
    runner = _build_runner(backend, project_id, tmp_path)

    runner.run(
        [RegionLoader, GridLoader],
        sources={"region": region_src.id, "grid_cells": grid_src.id},
        params_by_role={
            "region": {
                "bounds": {"bbox": (0.0, 0.0, 1.0, 1.0)},
                "feature_type_id": str(region_ftype.id),
                # buffer off → a single (analysis) region; this suite tests the
                # grid loader, not the buffered acquisition region that
                # RegionLoader also emits when buffer_m > 0.
                "buffer_m": 0.0,
            },
            "grid_cells": {
                "cell_size_deg": 0.5,  # 2x2 = 4 cells
                "feature_type_id": str(grid_ftype.id),
            },
        },
    )
    runner.run(
        [RegionLoader, GridLoader],
        sources={"region": region_src.id, "grid_cells": grid_src.id},
        params_by_role={
            "region": {
                "bounds": {"bbox": (0.0, 0.0, 1.0, 1.0)},
                "feature_type_id": str(region_ftype.id),
                # buffer off → a single (analysis) region; this suite tests the
                # grid loader, not the buffered acquisition region that
                # RegionLoader also emits when buffer_m > 0.
                "buffer_m": 0.0,
            },
            "grid_cells": {
                "cell_size_deg": 0.25,  # 4x4 = 16 cells
                "feature_type_id": str(grid_ftype.id),
            },
        },
    )

    grid_features = backend.feature.list_current_features(feature_type_slug="grid_cell")
    assert len(grid_features) == 16


@pytest.mark.integration
def test_grid_loader_rejects_unknown_region_record_ref(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """If the upstream region's ``source_record_ref`` doesn't match
    GridLoaderParams.region_record_ref, the loader raises rather
    than silently picking the wrong feature. (Was previously a
    silent fallback when exactly one upstream feature existed.)"""
    backend, project_id = project_backend
    region_ftype, region_src, grid_ftype, grid_src = _seed(backend)
    runner = _build_runner(backend, project_id, tmp_path)

    with pytest.raises(Exception, match="not found in upstream"):
        runner.run(
            [RegionLoader, GridLoader],
            sources={"region": region_src.id, "grid_cells": grid_src.id},
            params_by_role={
                "region": {
                    "bounds": {"bbox": (0.0, 0.0, 1.0, 1.0)},
                    "feature_type_id": str(region_ftype.id),
                    # buffer off → a single (analysis) region; this suite tests
                    # the grid loader, not the buffered acquisition region that
                    # RegionLoader also emits when buffer_m > 0.
                    "buffer_m": 0.0,
                },
                "grid_cells": {
                    "cell_size_deg": 0.5,
                    "feature_type_id": str(grid_ftype.id),
                    # RegionLoader's default source_record_ref is
                    # 'project_region'; this asks GridLoader to find
                    # 'metro_region' which doesn't exist.
                    "region_record_ref": "metro_region",
                },
            },
        )


@pytest.mark.integration
def test_grid_loader_validates_cell_size(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend
    region_ftype, region_src, grid_ftype, grid_src = _seed(backend)
    runner = _build_runner(backend, project_id, tmp_path)

    with pytest.raises(LoaderRegistryError, match="cell_size_deg"):
        runner.run(
            [RegionLoader, GridLoader],
            sources={"region": region_src.id, "grid_cells": grid_src.id},
            params_by_role={
                "region": {
                    "bounds": {"bbox": (0.0, 0.0, 1.0, 1.0)},
                    "feature_type_id": str(region_ftype.id),
                    # buffer off → a single (analysis) region; this suite tests
                    # the grid loader, not the buffered acquisition region that
                    # RegionLoader also emits when buffer_m > 0.
                    "buffer_m": 0.0,
                },
                "grid_cells": {
                    "cell_size_deg": 0.0,  # invalid
                    "feature_type_id": str(grid_ftype.id),
                },
            },
        )

    # Runner validates each loader's params at the start of its
    # iteration (not all upfront). So region runs and writes its
    # feature, then grid_cells fails at *its* params-validation
    # step before any grid_cells ingestion_run is opened. Verify:
    # no orphan grid_cell row (failure was pre-write), but the
    # region row IS persisted (per-loader atomicity, not cross-
    # loader rollback).
    assert backend.feature.list_current_features(feature_type_slug="grid_cell") == []
    assert len(backend.feature.list_current_features(feature_type_slug="region")) == 1
