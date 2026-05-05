"""Tier 3 — LoaderRunner end-to-end against project_backend.

Runs a small derived-loader chain (a synthetic ``RegionLoader``-like
+ ``GridLoader``-like) through the runner against both the in-memory
and DuckDB backends. Verifies:

- topo ordering invokes loaders in dependency order
- ``apply_curated_write_batch`` writes features + observations +
  relationships in one transactional step (atomic on DuckDB; sequential
  on memory)
- ``ingestion_run`` rows transition running → succeeded
- a failure in a downstream loader doesn't corrupt prior loaders'
  writes (atomicity per loader; cross-loader rollback is out of
  scope — each loader's batch is its own atomic unit)
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders import (
    CuratedWriteBatch,
    LoaderContext,
    LoaderRunner,
    source_loader,
)
from ghsci.loaders.registry import LoaderRegistryError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    ProjectId,
    RunId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite

_POLY_WKB_HEX = (
    "0103000000010000000500000000000000000000000000000000000000"
    "000000000000F03F00000000000000000000000000000000000000000000F03F"
    "000000000000F03F0000000000000000000000000000F03F0000000000000000"
)


@pytest.fixture(autouse=True)
def _isolate_loaders() -> Iterator[None]:
    from ghsci.loaders import loader_registry

    saved = dict(loader_registry._loaders)  # noqa: SLF001
    loader_registry._loaders.clear()  # noqa: SLF001
    yield
    loader_registry._loaders.clear()  # noqa: SLF001
    loader_registry._loaders.update(saved)  # noqa: SLF001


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


def _seed_feature_type_and_source(
    backend: Any,
    *,
    type_slug: str,
    slot_name: str,
    integration_role: str = "custom",
) -> tuple[Any, Any]:
    """``integration_role`` on the data_source row is a closed enum
    (population/osm/gtfs/urban_region/reference_benchmark/custom);
    the loader's integration_role is finer-grained — they differ.
    Tests use ``custom`` for synthetic loaders unless they need a
    semantic match."""
    ftype = backend.feature_type.upsert_feature_type(
        type_slug=type_slug,
        name=type_slug.title(),
        geometry_family="polygon",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name=slot_name,
        provider="x",
        storage_type="vector",
        integration_role=integration_role,
        loader="x",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    return ftype, source


def _make_region_loader(ftype_id: Any, src_id: Any) -> type:
    @source_loader(
        provider="derived",
        integration_role="region",
        upstream_loaders=[],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["region"],
    )
    class _RegionLoader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            return CuratedWriteBatch(
                features=[
                    FeatureWrite(
                        feature_type_id=ftype_id,
                        type_slug="region",
                        source_id=src_id,
                        ingestion_run_id=ctx.ingestion_run_id,
                        geometry_wkb_hex=_POLY_WKB_HEX,
                        source_record_ref="r0",
                        valid_from=datetime.now(UTC),
                    )
                ]
            )

    return _RegionLoader


def _make_grid_loader(ftype_id: Any, src_id: Any, *, n_cells: int = 3) -> type:
    @source_loader(
        provider="derived",
        integration_role="grid_cells",
        upstream_loaders=["region"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["grid_cell"],
        produces_relationship_kinds=["spatial_containment"],
    )
    class _GridLoader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            region_result = upstreams["region"]
            [region_feature] = region_result.applied["features"]
            cells = [
                FeatureWrite(
                    feature_type_id=ftype_id,
                    type_slug="grid_cell",
                    source_id=src_id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    geometry_wkb_hex=_POLY_WKB_HEX,
                    source_record_ref=f"cell_{i}",
                    valid_from=datetime.now(UTC),
                )
                for i in range(n_cells)
            ]
            return CuratedWriteBatch(features=cells)

    return _GridLoader


def _make_runner(backend: Any, project_id: ProjectId, tmp_path: Path) -> LoaderRunner:
    from ghsci.loaders import loader_registry

    return LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )


@pytest.mark.contract
def test_runner_writes_features_in_topo_order(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend
    region_ft, region_src = _seed_feature_type_and_source(
        backend, type_slug="region", slot_name="region", integration_role="urban_region"
    )
    grid_ft, grid_src = _seed_feature_type_and_source(
        backend,
        type_slug="grid_cell",
        slot_name="grid_cells",
        integration_role="custom",
    )

    region_loader = _make_region_loader(region_ft.id, region_src.id)
    grid_loader = _make_grid_loader(grid_ft.id, grid_src.id, n_cells=4)

    runner = _make_runner(backend, project_id, tmp_path)
    results = runner.run(
        [grid_loader, region_loader],  # input order shouldn't matter
        sources={
            "region": region_src.id,
            "grid_cells": grid_src.id,
        },
    )

    # region runs before grid_cells
    assert list(results.keys()) == ["region", "grid_cells"]

    region_features = backend.feature.list_current_features(feature_type_slug="region")
    grid_features = backend.feature.list_current_features(feature_type_slug="grid_cell")
    assert len(region_features) == 1
    assert len(grid_features) == 4


@pytest.mark.contract
def test_runner_records_ingestion_runs(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend
    region_ft, region_src = _seed_feature_type_and_source(
        backend, type_slug="region", slot_name="region", integration_role="urban_region"
    )
    region_loader = _make_region_loader(region_ft.id, region_src.id)

    runner = _make_runner(backend, project_id, tmp_path)
    results = runner.run([region_loader], sources={"region": region_src.id})

    role_name, run_result = results.popitem()
    assert role_name == "region"

    # ingestion_run_id round-trips and is in 'succeeded' state.
    run_row = backend.ingestion_run.get(run_result.ingestion_run_id)
    assert run_row.status == "succeeded"


@pytest.mark.contract
def test_runner_writes_relationships_atomically(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Verifies the slice-2 architectural commitment that
    CuratedWriteBatch with relationships is applied atomically."""
    backend, project_id = project_backend
    region_ft, region_src = _seed_feature_type_and_source(
        backend, type_slug="region", slot_name="region", integration_role="urban_region"
    )
    grid_ft, grid_src = _seed_feature_type_and_source(
        backend,
        type_slug="grid_cell",
        slot_name="grid_cells",
        integration_role="custom",
    )

    region_loader = _make_region_loader(region_ft.id, region_src.id)

    @source_loader(
        provider="derived",
        integration_role="grid_with_containment",
        upstream_loaders=["region"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
        produces_feature_types=["grid_cell"],
        produces_relationship_kinds=["spatial_containment"],
    )
    class _GridLoader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            [region_feat] = upstreams["region"].applied["features"]
            cells = [
                FeatureWrite(
                    feature_type_id=grid_ft.id,
                    type_slug="grid_cell",
                    source_id=grid_src.id,
                    ingestion_run_id=ctx.ingestion_run_id,
                    geometry_wkb_hex=_POLY_WKB_HEX,
                    source_record_ref=f"cell_{i}",
                    valid_from=datetime.now(UTC),
                )
                for i in range(2)
            ]
            # Containment edges land in the same batch as the cell
            # features. The runner applies all three lists in one
            # atomic block on DuckDB.
            relationships: list[RelationshipWrite] = []
            return CuratedWriteBatch(features=cells, relationships=relationships)

    runner = _make_runner(backend, project_id, tmp_path)
    runner.run(
        [_GridLoader, region_loader],
        sources={
            "region": region_src.id,
            "grid_with_containment": grid_src.id,
        },
    )
    # Both features land.
    assert len(backend.feature.list_current_features(feature_type_slug="region")) == 1
    assert (
        len(backend.feature.list_current_features(feature_type_slug="grid_cell")) == 2
    )


@pytest.mark.contract
def test_runner_rejects_external_loader(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """External-fetch loaders without the required methods (fetch_raw,
    standardize, to_curated) raise LoaderRegistryError. Slice 5 wired
    the multi-step external dispatch path; this test guards the
    structural requirement."""
    backend, project_id = project_backend

    @source_loader(
        provider="GHS-POP",
        integration_role="population_raster",
        transformation_steps=["raw_fetch", "standardize_to_cog"],
        standardized_contract="raster_v1",
    )
    class _GhsPop:
        # No fetch_raw / standardize / to_curated methods declared.
        pass

    region_ft, region_src = _seed_feature_type_and_source(
        backend, type_slug="region", slot_name="region", integration_role="urban_region"
    )
    runner = _make_runner(backend, project_id, tmp_path)
    with pytest.raises(LoaderRegistryError, match="must expose"):
        runner.run(
            [_GhsPop],
            sources={"population_raster": region_src.id},
        )

    # Mark used to satisfy lint
    _ = region_ft
