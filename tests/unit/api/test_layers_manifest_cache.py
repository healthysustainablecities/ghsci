"""The materialized layers manifest must agree with the archives on disk.

The cache is keyed by BUILD VERSION, but PMTiles archives are published one
layer at a time by a build that runs past the moment the manifest can first be
materialized. So a manifest built mid-build freezes a partial view — a layer
whose archive had not landed advertises no ``pmtiles_url`` — and, since the
version still matches, that row is served for the life of the generation. The
client then falls back to the dynamic MVT route and regenerates whole-city
tiles from DuckDB on every pan and zoom (observed on Rome: the manifest was
materialized 2 minutes before the network archive was published, and street
tiles were generated per viewport from then on).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.api.map_generation import MapGeneration
from ghsci.api.routes.layers import _cached_tile_coverage_ok, _published_tile_slugs
from ghsci.storage.ids import ProjectId

pytestmark = [pytest.mark.unit]


@pytest.fixture
def generation() -> MapGeneration:
    return MapGeneration(
        config_hash="a" * 64, apply_run_id=uuid4(), schema_version="b" * 12
    )


def _tiles_dir(root: Path, project_id: ProjectId, generation: MapGeneration) -> Path:
    directory = (
        root / "artifacts" / str(project_id) / "tiles" / generation.data_generation
    )
    directory.mkdir(parents=True, exist_ok=True)
    return directory


@pytest.fixture
def patched_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "ghsci.api.routes.layers.resolve_paths",
        lambda request, project_id: SimpleNamespace(
            artifact_root=tmp_path / "artifacts" / str(project_id)
        ),
    )
    return tmp_path


def _cached(*slugs_with_tiles: str) -> dict[str, Any]:
    layers = [
        {"type_slug": "region", "pmtiles_url": None},
        {"type_slug": "grid_cell", "pmtiles_url": None},
        {"type_slug": "network", "pmtiles_url": None},
        {"type_slug": "sample_point", "pmtiles_url": None},
    ]
    for layer in layers:
        if layer["type_slug"] in slugs_with_tiles:
            layer["pmtiles_url"] = f"/api/v1/.../{layer['type_slug']}.pmtiles"
    return {"layers": layers}


def test_manifest_frozen_before_an_archive_landed_is_rejected(
    patched_paths: Path, generation: MapGeneration
) -> None:
    """The Rome failure: cached mid-build, network published afterwards."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(patched_paths, pid, generation)
    for slug in ("grid_cell", "sample_point", "network"):
        (directory / f"{slug}.pmtiles").write_bytes(b"PMTiles\x03")

    stale = _cached("grid_cell", "sample_point")

    assert not _cached_tile_coverage_ok(None, pid, generation, stale)
    assert _cached_tile_coverage_ok(
        None, pid, generation, _cached("grid_cell", "sample_point", "network")
    )


def test_manifest_advertising_a_deleted_archive_is_rejected(
    patched_paths: Path, generation: MapGeneration
) -> None:
    """The reverse case — every tile request would 404 against a retired
    generation whose files were reclaimed."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(patched_paths, pid, generation)
    (directory / "grid_cell.pmtiles").write_bytes(b"PMTiles\x03")

    assert not _cached_tile_coverage_ok(
        None, pid, generation, _cached("grid_cell", "network")
    )


def test_staged_temps_and_a_missing_directory_are_not_published_archives(
    patched_paths: Path, generation: MapGeneration
) -> None:
    """A build in flight stages ``.slug-<uuid>.pmtiles`` next to the published
    ones; counting those would call a half-written archive published."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(patched_paths, pid, generation)
    (directory / "grid_cell.pmtiles").write_bytes(b"PMTiles\x03")
    (directory / ".network-1234.pmtiles").write_bytes(b"partial")
    (directory / ".sample_point-9999.native.pmtiles").write_bytes(b"partial")

    assert _published_tile_slugs(None, pid, generation) == {"grid_cell"}

    missing = MapGeneration(
        config_hash="c" * 64, apply_run_id=uuid4(), schema_version="d" * 12
    )
    assert _published_tile_slugs(None, pid, missing) == set()
    assert _cached_tile_coverage_ok(None, pid, missing, _cached())
