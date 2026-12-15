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

from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.api.layers_service import (
    LayersManifestResponse,
    manifest_cache_miss,
    tile_coverage_matches,
)
from ghsci.api.map_generation import MapGeneration
from ghsci.api.routes.layers import _published_tile_archives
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


def _cached(*slugs_with_tiles: str, **revisions: str) -> dict[str, Any]:
    """A cached manifest advertising an archive for each of ``slugs_with_tiles``,
    a revisioned one (``sample_point="<revision>"``) at its revision."""
    layers = [
        {"type_slug": "region", "pmtiles_url": None},
        {"type_slug": "grid_cell", "pmtiles_url": None},
        {"type_slug": "network", "pmtiles_url": None},
        {"type_slug": "sample_point", "pmtiles_url": None},
    ]
    for layer in layers:
        slug = layer["type_slug"]
        if slug in revisions:
            layer["pmtiles_url"] = f"/api/v1/.../{slug}.pmtiles?v=x&r={revisions[slug]}"
        elif slug in slugs_with_tiles:
            layer["pmtiles_url"] = f"/api/v1/.../{slug}.pmtiles?v=x"
    return {"layers": layers}


def _coverage_ok(
    pid: ProjectId, generation: MapGeneration, cached: dict[str, Any]
) -> bool:
    """The manifest route's coverage check: ``cached`` against the disk."""
    return tile_coverage_matches(
        cached, _published_tile_archives(None, pid, generation)
    )


def _publish_revision_of(
    directory: Path, revision: str, *, current: bool = True
) -> None:
    """A revisioned archive; ``current`` points the layer at it."""
    (directory / f"sample_point.{revision}.pmtiles").write_bytes(b"PMTiles\x03")
    if current:
        (directory / "sample_point.revision").write_text(revision)


def test_manifest_frozen_before_an_archive_landed_is_rejected(
    patched_paths: Path, generation: MapGeneration
) -> None:
    """The Rome failure: cached mid-build, network published afterwards."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(patched_paths, pid, generation)
    for slug in ("sample_point", "network"):
        (directory / f"{slug}.pmtiles").write_bytes(b"PMTiles\x03")

    stale = _cached("sample_point")

    assert not _coverage_ok(pid, generation, stale)
    assert _coverage_ok(pid, generation, _cached("sample_point", "network"))


def test_manifest_advertising_a_deleted_archive_is_rejected(
    patched_paths: Path, generation: MapGeneration
) -> None:
    """The reverse case — every tile request would 404 against a retired
    generation whose files were reclaimed."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(patched_paths, pid, generation)
    (directory / "sample_point.pmtiles").write_bytes(b"PMTiles\x03")

    assert not _coverage_ok(pid, generation, _cached("sample_point", "network"))


def test_staged_temps_and_a_missing_directory_are_not_published_archives(
    patched_paths: Path, generation: MapGeneration
) -> None:
    """A build in flight stages ``.slug-<uuid>.pmtiles`` next to the published
    ones; counting those would call a half-written archive published."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(patched_paths, pid, generation)
    (directory / "sample_point.pmtiles").write_bytes(b"PMTiles\x03")
    (directory / ".network-1234.pmtiles").write_bytes(b"partial")
    (directory / ".sample_point-9999.native.pmtiles").write_bytes(b"partial")

    assert _published_tile_archives(None, pid, generation) == {"sample_point": None}

    missing = MapGeneration(
        config_hash="c" * 64, apply_run_id=uuid4(), schema_version="d" * 12
    )
    assert _published_tile_archives(None, pid, missing) == {}
    assert _coverage_ok(pid, missing, _cached())


def test_manifest_naming_a_superseded_revision_is_rejected(
    patched_paths: Path, generation: MapGeneration
) -> None:
    """Same generation, republished archive: only the revision tells the cache
    its manifest is stale."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(patched_paths, pid, generation)
    _publish_revision_of(directory, "a" * 12)
    assert _coverage_ok(pid, generation, _cached(sample_point="a" * 12))

    _publish_revision_of(directory, "b" * 12)  # both stay on disk; b is current

    assert not _coverage_ok(pid, generation, _cached(sample_point="a" * 12))
    assert _coverage_ok(pid, generation, _cached(sample_point="b" * 12))
    # A manifest cached before any revision existed names the plain archive.
    assert not _coverage_ok(pid, generation, _cached("sample_point"))


def test_a_revision_counts_only_while_its_archive_exists(
    patched_paths: Path, generation: MapGeneration
) -> None:
    """A pointer is a claim; the file is the proof. An unreadable pointer, or one
    naming a pruned or never-published file, publishes nothing."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(patched_paths, pid, generation)
    (directory / "sample_point.revision").write_text("c" * 12)  # no such archive
    assert _published_tile_archives(None, pid, generation) == {}

    _publish_revision_of(directory, "d" * 12, current=False)
    assert _published_tile_archives(None, pid, generation) == {}  # still unpointed

    (directory / "sample_point.revision").write_text("../escape")
    assert _published_tile_archives(None, pid, generation) == {}

    (directory / "sample_point.revision").write_text("d" * 12)
    assert _published_tile_archives(None, pid, generation) == {"sample_point": "d" * 12}


def test_cache_miss_names_the_first_check_that_fails(
    generation: MapGeneration, tmp_path: Path
) -> None:
    """no_row, then version_mismatch, shape_invalid, tile_coverage_changed,
    rasters_changed; no archive listing (``None``) skips the coverage check."""
    hit = LayersManifestResponse(
        project_id="p", version=generation.version, has_data=True, layers=[]
    ).model_dump(mode="json")
    miss = partial(manifest_cache_miss, artifact_root=tmp_path)

    assert miss(None, generation, {}) == "no_row"
    assert miss({"version": "old"}, generation, {}) == "version_mismatch"
    assert miss({**hit, "bogus": 1}, generation, {}) == "shape_invalid"
    assert miss(hit, generation, {"sample_point": None}) == "tile_coverage_changed"
    assert miss({**hit, "raster_keys": ["k"]}, generation, {}) is None
    (tmp_path / "rasters").mkdir()
    (tmp_path / "rasters" / "k.tif").write_bytes(b"")
    assert miss({**hit, "raster_keys": ["k"]}, generation, {}) == "rasters_changed"
    assert miss(hit, generation, {}) is None
    assert miss(hit, generation, None) is None


def test_an_archive_the_build_does_not_make_is_not_compared(
    patched_paths: Path, generation: MapGeneration
) -> None:
    """A grid archive left by an older build in a reused generation directory is
    never advertised, so its presence must not miss the cache forever."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(patched_paths, pid, generation)
    (directory / "grid_cell.pmtiles").write_bytes(b"PMTiles\x03")
    (directory / "network.pmtiles").write_bytes(b"PMTiles\x03")

    assert _coverage_ok(pid, generation, _cached("network"))
    assert not _coverage_ok(pid, generation, _cached())
