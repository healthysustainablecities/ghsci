"""The analytics lane, end to end: materialize a snapshot, then query it.

The value being tested is that an analysis can answer a real question — "what
is the population-weighted mean of this indicator across the grid" — from
files alone, touching no database. If that holds, batch work can be moved off
the store without changing what it computes.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ghsci.analytics import (
    SnapshotNotFoundError,
    open_generation_snapshot,
)
from ghsci.spatial.snapshots import (
    MANIFEST_NAME,
    SnapshotLayerSpec,
    materialize_generation_snapshots,
    snapshots_root,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.backends import (
    CONTRACT_BACKENDS,
    ingestion_run,
    open_backend,
    open_project,
)

_POLY_WKB_HEX = (
    "0103000000010000000500000000000000000000000000000000000000000000000000F03F"
    "0000000000000000000000000000F03F000000000000F03F00000000000000000000000000"
    "00F03F00000000000000000000000000000000"
)
_LAYERS = (SnapshotLayerSpec("grid_cell", include_observation="population_total"),)
_GENERATION = "22222222-2222-2222-2222-222222222222"
_POPULATIONS = (10.0, 20.0, 70.0)


@pytest.fixture(params=CONTRACT_BACKENDS)
def project_backend(request: Any, tmp_path: Path) -> Any:
    with open_backend(request.param, tmp_path / "home") as backend:
        yield open_project(backend).backend


def _seed(backend: Any) -> list[Any]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "GHS-POP",
            "attribution": "© JRC",
            "license": "CC-BY-4.0",
            "citations": ["x"],
        },
    )
    run = ingestion_run(backend)
    features = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug="grid_cell",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_POLY_WKB_HEX,
                source_record_ref=f"cell-{index}",
                valid_from=datetime.now(UTC),
            )
            for index in range(len(_POPULATIONS))
        ]
    )
    backend.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=feature.id,
                source_id=source.id,
                ingestion_run_id=run,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=population,
                unit="people",
                valid_from=datetime.now(UTC),
            )
            for feature, population in zip(features, _POPULATIONS, strict=True)
        ]
    )
    return list(features)


def _materialize(backend: Any, root: Path) -> None:
    for phase in ("geometry", "results"):
        materialize_generation_snapshots(
            project_backend=backend,
            artifact_root=root,
            data_generation=_GENERATION,
            phase=phase,
            layers=_LAYERS,
        )


@pytest.mark.integration
def test_a_published_snapshot_answers_a_real_question(
    project_backend: Any, tmp_path: Path
) -> None:
    """Population-weighted mean over the grid, computed from files only."""
    _seed(project_backend)
    root = tmp_path / "artifacts"
    _materialize(project_backend, root)

    snapshot = open_generation_snapshot(root)

    assert snapshot.data_generation == _GENERATION
    assert snapshot.layers == ("grid_cell",)
    with snapshot.session() as con:
        count, total, weighted = con.execute(
            "SELECT count(*), sum(population_total), "
            "sum(population_total * 2) / sum(population_total) FROM grid_cell"
        ).fetchone()
        # Geometry is typed off the file's own metadata — no cast, no hint.
        geometry_type, area = con.execute(
            "SELECT typeof(geometry), ST_Area(geometry) FROM grid_cell LIMIT 1"
        ).fetchone()
        long_rows = con.execute(
            "SELECT attribute_key, count(*) FROM observations GROUP BY 1"
        ).fetchall()

    assert count == len(_POPULATIONS)
    assert total == pytest.approx(sum(_POPULATIONS))
    assert weighted == pytest.approx(2.0)
    assert geometry_type.startswith("GEOMETRY")
    assert area == pytest.approx(1.0)  # the fixture ring is a unit square
    assert long_rows == [("population_total", len(_POPULATIONS))]


@pytest.mark.integration
def test_latest_is_resolved_by_manifest_time_not_directory_name(
    project_backend: Any, tmp_path: Path
) -> None:
    """Generation ids are UUIDs, so the newest directory is not the last one
    alphabetically. Resolving by name would return an arbitrary generation."""
    _seed(project_backend)
    root = tmp_path / "artifacts"
    _materialize(project_backend, root)
    # A generation that sorts FIRST by name but is older by manifest time.
    older = snapshots_root(root) / "00000000-0000-0000-0000-000000000000"
    older.mkdir(parents=True)
    (older / MANIFEST_NAME).write_text(
        json.dumps(
            {
                "snapshot_schema_version": 1,
                "data_generation": older.name,
                "created_at": "2000-01-01T00:00:00Z",
                "files": {},
            }
        )
    )

    assert open_generation_snapshot(root).data_generation == _GENERATION
    assert open_generation_snapshot(root, older.name).data_generation == older.name


@pytest.mark.integration
def test_an_incomplete_build_is_an_error_not_an_empty_result(tmp_path: Path) -> None:
    """The manifest's absence means the build did not finish. Returning zero
    rows instead would turn an incomplete build into a wrong answer."""
    root = tmp_path / "artifacts"
    partial = snapshots_root(root) / _GENERATION
    partial.mkdir(parents=True)
    (partial / "grid_cell.parquet").write_bytes(b"")

    with pytest.raises(SnapshotNotFoundError):
        open_generation_snapshot(root)
    with pytest.raises(SnapshotNotFoundError):
        open_generation_snapshot(root, _GENERATION)


@pytest.mark.integration
def test_a_newer_schema_version_is_refused(tmp_path: Path) -> None:
    """Forward compatibility is not claimed: a snapshot written by a newer
    build may carry files this reader does not understand."""
    root = tmp_path / "artifacts"
    directory = snapshots_root(root) / _GENERATION
    directory.mkdir(parents=True)
    (directory / MANIFEST_NAME).write_text(
        json.dumps(
            {
                "snapshot_schema_version": 99,
                "data_generation": _GENERATION,
                "created_at": "2030-01-01T00:00:00Z",
                "files": {},
            }
        )
    )

    with pytest.raises(SnapshotNotFoundError, match="schema version 99"):
        open_generation_snapshot(root, _GENERATION)
