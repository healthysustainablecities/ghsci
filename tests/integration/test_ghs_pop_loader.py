"""Tier 4 — full Region → Grid → GhsPop chain end-to-end.

Per ``19_POPULATION_VERTICAL_SLICE.md`` "Verification by Phase 6":
this exercises the multi-step external loader contract on top of
the derived-loader chain established in slices 3-4. Population
observations land on grid_cell features keyed by ``source_record_ref``.

v1 uses a CSV-backed source format (cell_record_ref,population). The
real GHS-POP raster path is a follow-up alongside the rasterio +
exactextract toolchain.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders.builtins.grid import GridLoader
from ghsci.loaders.builtins.population import GhsPopLoader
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


def _seed_full_chain(backend: Any) -> dict[str, Any]:
    """Pre-register feature_types + data_sources for region,
    grid_cells, and population. Returns a dict of row records the
    test can use to feed runner params."""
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


def _build_runner(backend: Any, project_id: ProjectId, tmp_path: Path) -> LoaderRunner:
    return LoaderRunner(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )


def _write_pop_csv(path: Path, rows: list[tuple[str, float]]) -> None:
    path.write_text(
        "cell_record_ref,population\n" + "\n".join(f"{ref},{val}" for ref, val in rows)
    )


@pytest.mark.integration
def test_full_chain_writes_population_observations(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """Region → Grid → GhsPop: population observations land on every
    grid_cell named in the CSV with the correct value + unit."""
    backend, project_id = project_backend
    seeded = _seed_full_chain(backend)

    csv_path = tmp_path / "pop.csv"
    _write_pop_csv(
        csv_path,
        [
            ("cell_0_0", 100.0),
            ("cell_0_1", 200.0),
            ("cell_1_0", 300.0),
            ("cell_1_1", 400.0),
        ],
    )

    runner = _build_runner(backend, project_id, tmp_path)
    results = runner.run(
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

    # Topo order: region runs, grid_cells runs, population runs.
    assert list(results.keys()) == ["region", "grid_cells", "population"]

    # 4 observations land, one per cell, each with the right value.
    grid_features = backend.feature.list_current_features(feature_type_slug="grid_cell")
    expected = {
        "cell_0_0": 100.0,
        "cell_0_1": 200.0,
        "cell_1_0": 300.0,
        "cell_1_1": 400.0,
    }
    for cell in grid_features:
        obs = backend.observation.list_for_feature(cell.id)
        assert len(obs) == 1
        assert obs[0].attribute_key == "population_total"
        assert obs[0].unit == "people"
        assert obs[0].value_numeric == expected[cell.source_record_ref]


@pytest.mark.integration
def test_ghs_pop_loader_skips_unknown_cell_refs(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """CSV rows referencing cells that don't exist are silently
    skipped (slice 5.x will route them to ingestion_quarantine).
    Known cells still get their observation."""
    backend, project_id = project_backend
    seeded = _seed_full_chain(backend)

    csv_path = tmp_path / "pop.csv"
    _write_pop_csv(
        csv_path,
        [
            ("cell_0_0", 100.0),
            ("cell_99_99", 999.0),  # nonexistent
        ],
    )

    runner = _build_runner(backend, project_id, tmp_path)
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

    # Only one observation — the known cell.
    [cell_0_0] = [
        c
        for c in backend.feature.list_current_features(feature_type_slug="grid_cell")
        if c.source_record_ref == "cell_0_0"
    ]
    obs = backend.observation.list_for_feature(cell_0_0.id)
    assert len(obs) == 1
    assert obs[0].value_numeric == 100.0


@pytest.mark.integration
def test_ghs_pop_loader_raw_is_content_addressed(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """fetch_raw lands the source under raw_dir/<sha256_prefix>/<name>
    so re-fetching identical content is a no-op (architectural
    "Raw is content-addressed" rule)."""
    backend, project_id = project_backend
    seeded = _seed_full_chain(backend)

    csv_path = tmp_path / "pop.csv"
    _write_pop_csv(csv_path, [("cell_0_0", 50.0)])

    runner = _build_runner(backend, project_id, tmp_path)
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

    # Raw landed under the population role's raw_dir, in a sha256-
    # prefixed subdir, with the original filename preserved.
    pop_raw = tmp_path / "scratch" / "population" / "raw"
    landed = list(pop_raw.rglob("pop.csv"))
    assert len(landed) == 1
    # First-8-char subdir means the parent's name is 8 hex chars.
    assert len(landed[0].parent.name) == 8


@pytest.mark.integration
def test_ghs_pop_loader_validates_source_exists(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    backend, project_id = project_backend
    seeded = _seed_full_chain(backend)

    runner = _build_runner(backend, project_id, tmp_path)
    with pytest.raises(FileNotFoundError, match="does not exist"):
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
                "population": {"source_path": "/nonexistent.csv"},
            },
        )


@pytest.mark.integration
def test_ghs_pop_loader_rejects_unsupported_format(
    project_backend: tuple[Any, ProjectId], tmp_path: Path
) -> None:
    """``GhsPopLoaderParams`` validates ``format`` against a closed
    enum: csv, raster, or None (auto-detect). Other values fail
    loud at the validator layer rather than silently producing
    wrong results downstream.

    M7 expanded the supported set to include ``raster``; this test
    ensures the validator still rejects truly-unsupported formats
    (was: explicit ``raster`` on a CSV, now: actually unsupported)."""
    backend, project_id = project_backend
    seeded = _seed_full_chain(backend)
    csv_path = tmp_path / "pop.csv"
    _write_pop_csv(csv_path, [("cell_0_0", 100.0)])

    runner = _build_runner(backend, project_id, tmp_path)
    with pytest.raises(LoaderRegistryError, match="unsupported format"):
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
                "population": {"source_path": str(csv_path), "format": "netcdf"},
            },
        )
