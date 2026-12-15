"""Build-plane PMTiles publication over a real DuckDB layer."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry
import shapely.wkb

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


def _seed_one_cell(project: Any, geometry_wkb_hex: str = _POLYGON) -> None:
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
                geometry_wkb_hex=geometry_wkb_hex,
                source_record_ref="cell-1",
                valid_from=datetime.now(UTC),
            )
        ]
    )


def _published(generation: Path, slug: str = "grid_cell") -> Path:
    """The archive a generation currently serves for ``slug``."""
    return generation / archive_name(slug, published_archives(generation)[slug])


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
        archive = _published(tmp_path / "artifacts" / "tiles" / "generation-1")
        assert archive.read_bytes().startswith(b"PMTiles\x03")
        assert not list(archive.parent.glob(".*.fgb"))
        assert not list(archive.parent.glob(".*.pmtiles"))
        assert assets[0].zone == "serving"
        assert assets[0].format == "pmtiles"
        assert assets[0].metadata_json["data_generation"] == "generation-1"


@pytest.mark.integration
def test_an_unchanged_layer_is_reused_not_rebuilt(tmp_path: Path) -> None:
    """Reusing an existing archive is only sound while its inputs are unchanged,
    so every archive is named for what it was built from: unchanged geometry is
    not built again, which keeps an indicator-only rerun cheap."""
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

        def build() -> Path:
            """The archive the layer is now served from."""
            materialize_pmtiles(
                project_backend=project,
                artifact_root=tmp_path / "artifacts",
                data_generation="generation-1",
                specs=(TileBuildSpec("grid_cell", minzoom=0, maxzoom=1),),
            )
            generation = tmp_path / "artifacts" / "tiles" / "generation-1"
            return generation / archive_name(
                "grid_cell", published_archives(generation)["grid_cell"]
            )

        # The second call must reuse, not rebuild.
        first = build()
        built = first.stat().st_mtime_ns
        assert build() == first
        assert first.stat().st_mtime_ns == built


@pytest.mark.integration
def test_a_new_generation_links_an_unchanged_layer_and_builds_a_changed_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every data preparation opens a new generation directory. A layer whose
    rows it did not touch names the archive an earlier generation built, so it
    takes that file (a hard link: same bytes, no tippecanoe) instead of building
    it again; a layer whose rows changed names a new archive and is built."""
    if shutil.which("tippecanoe") is None:
        pytest.skip("tippecanoe is not installed")
    import ghsci.spatial.pmtiles as pmtiles_module

    built: list[str] = []
    build_archive = pmtiles_module._build_archive

    def counted(**kwargs: Any) -> tuple[float, float]:
        built.append(kwargs["spec"].type_slug)
        return build_archive(**kwargs)

    monkeypatch.setattr(pmtiles_module, "_build_archive", counted)
    tiles = tmp_path / "artifacts" / "tiles"
    spec = TileBuildSpec("grid_cell", minzoom=0, maxzoom=1)

    with duckdb_backend(tmp_path) as backend:
        project = backend.open_project_backend(ProjectId(uuid4()))
        _seed_one_cell(project)

        def publish(generation: str) -> Path:
            materialize_pmtiles(
                project_backend=project,
                artifact_root=tmp_path / "artifacts",
                data_generation=generation,
                specs=(spec,),
            )
            return _published(tiles / generation)

        first = publish("generation-1")
        second = publish("generation-2")
        assert built == ["grid_cell"]
        assert second.name == first.name
        assert second.stat().st_ino == first.stat().st_ino
        assert second.read_bytes() == first.read_bytes()

        _seed_one_cell(
            project, shapely.wkb.dumps(shapely.geometry.box(2, 2, 3, 3)).hex()
        )
        third = publish("generation-3")
        assert built == ["grid_cell", "grid_cell"]
        assert third.name != first.name
