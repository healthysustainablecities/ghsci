"""Build-plane PMTiles publication over a real DuckDB layer."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.spatial.pmtiles import (
    TileBuildSpec,
    archive_name,
    materialize_pmtiles,
    published_archives,
)
from ghsci.storage.ids import DataSourceId, IngestionRunId, ProjectId
from ghsci.storage.interfaces.feature import FeatureWrite
from tests._support.duckdb_backend import duckdb_backend

_POLYGON = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"


def _seed_one_cell(project: Any) -> None:
    feature_type = project.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
    )
    source = project.source_catalog.register_or_get_source(
        slot_name="population",
        provider="custom",
        storage_type="vector",
        integration_role="population",
        loader="custom",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "Test",
            "attribution": "Test",
            "license": "CC0-1.0",
            "citations": ["Test"],
        },
    )
    project.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=feature_type.id,
                type_slug="grid_cell",
                source_id=DataSourceId(source.id),
                ingestion_run_id=IngestionRunId(uuid4()),
                geometry_wkb_hex=_POLYGON,
                source_record_ref="cell-1",
                valid_from=datetime.now(UTC),
            )
        ]
    )


@pytest.mark.integration
def test_pmtiles_build_is_atomic_and_catalogued(tmp_path: Path) -> None:
    if shutil.which("tippecanoe") is None:
        pytest.skip("tippecanoe is not installed")

    with duckdb_backend(tmp_path) as backend:
        project = backend.open_project_backend(ProjectId(uuid4()))
        _seed_one_cell(project)

        assets = materialize_pmtiles(
            project_backend=project,
            artifact_root=tmp_path / "artifacts",
            data_generation="generation-1",
            specs=(TileBuildSpec("grid_cell", minzoom=0, maxzoom=1),),
        )

        assert len(assets) == 1
        archive = tmp_path / "artifacts" / "tiles" / "generation-1/grid_cell.pmtiles"
        assert archive.read_bytes().startswith(b"PMTiles\x03")
        assert not list(archive.parent.glob(".*.fgb"))
        assert not list(archive.parent.glob(".*.pmtiles"))
        assert assets[0].zone == "serving"
        assert assets[0].format == "pmtiles"
        assert assets[0].metadata_json["data_generation"] == "generation-1"


@pytest.mark.integration
def test_a_pyramid_archive_joins_every_overview_zoom_and_native(
    tmp_path: Path,
) -> None:
    """Overview zooms and the native stage build separately, in parallel, and
    tile-join stitches them: the archive must span both, and no staged file
    may survive the build."""
    if shutil.which("tippecanoe") is None or shutil.which("tile-join") is None:
        pytest.skip("tippecanoe and tile-join are not installed")

    with duckdb_backend(tmp_path) as backend:
        project = backend.open_project_backend(ProjectId(uuid4()))
        _seed_one_cell(project)

        [asset] = materialize_pmtiles(
            project_backend=project,
            artifact_root=tmp_path / "artifacts",
            data_generation="generation-1",
            specs=(
                TileBuildSpec(
                    "grid_cell", minzoom=0, maxzoom=13, feature_policy="pyramid"
                ),
            ),
        )

    archive = tmp_path / "artifacts" / "tiles" / "generation-1" / "grid_cell.pmtiles"
    header = archive.read_bytes()[:127]
    assert header.startswith(b"PMTiles\x03")
    assert (header[100], header[101]) == (0, 13)  # min and max zoom
    assert not [p for p in archive.parent.iterdir() if p.name.startswith(".")]
    assert asset.metadata_json["maxzoom"] == 13


@pytest.mark.integration
def test_a_baked_layer_is_published_apart_while_a_geometry_layer_is_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reusing an existing archive is only sound while it is pure GEOMETRY.

    Geometry does not change within a generation, so skipping the rebuild keeps
    an indicator-only rerun cheap. A BAKED archive is derived data: the same
    generation can be re-run against different indicator results, and a file's
    existence says nothing about which values it holds. Reusing it published last
    run's numbers under breaks the client computed from this run's — wrong colours,
    no error, no blank. So a baked archive is a file of its own, named for what it
    was built from, and the geometry archive beside it is left alone.
    """
    if shutil.which("tippecanoe") is None:
        pytest.skip("tippecanoe is not installed")

    with duckdb_backend(tmp_path) as backend:
        project = backend.open_project_backend(ProjectId(uuid4()))
        feature_type = project.feature_type.upsert_feature_type(
            type_slug="grid_cell",
            name="Grid Cell",
            geometry_family="polygon",
        )
        source = project.source_catalog.register_or_get_source(
            slot_name="population",
            provider="custom",
            storage_type="vector",
            integration_role="population",
            loader="custom",
            upstream_version="v1",
            preset_id=None,
            citation={
                "title": "Test",
                "attribution": "Test",
                "license": "CC0-1.0",
                "citations": ["Test"],
            },
        )
        project.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=feature_type.id,
                    type_slug="grid_cell",
                    source_id=DataSourceId(source.id),
                    ingestion_run_id=IngestionRunId(uuid4()),
                    geometry_wkb_hex=_POLYGON,
                    source_record_ref="cell-1",
                    valid_from=datetime.now(UTC),
                )
            ]
        )

        def build(*, bake: bool) -> Path:
            """The archive the layer is now served from."""
            materialize_pmtiles(
                project_backend=project,
                artifact_root=tmp_path / "artifacts",
                data_generation="generation-1",
                specs=(
                    TileBuildSpec(
                        "grid_cell", minzoom=0, maxzoom=1, bake_indicators=bake
                    ),
                ),
            )
            generation = tmp_path / "artifacts" / "tiles" / "generation-1"
            return generation / archive_name(
                "grid_cell", published_archives(generation)["grid_cell"]
            )

        # Geometry only: the second call must reuse, not rebuild.
        first = build(bake=False)
        built = first.stat().st_mtime_ns
        assert build(bake=False) == first
        assert first.stat().st_mtime_ns == built

        # Baked: the discovered slug set is irrelevant to the decision — what
        # matters is that this archive now carries values, so it is a new file
        # and the geometry archive is untouched.
        monkeypatch.setattr(
            type(project.feature),
            "baked_indicator_slugs",
            lambda _self, _slug: ("population_per_sqkm",),
        )
        baked = build(bake=True)
        assert baked != first
        assert first.stat().st_mtime_ns == built
