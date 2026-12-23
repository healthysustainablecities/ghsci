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

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.api import layers_service
from ghsci.api.layers_service import (
    MaterializedLayersManifest,
    manifest_cache_miss,
    materialized_manifest,
    tile_coverage_matches,
)
from ghsci.api.map_generation import MapGeneration
from ghsci.spatial.pmtiles import published_archives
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


def _published_tile_archives(
    root: Path, project_id: ProjectId, generation: MapGeneration
) -> dict[str, str | None]:
    return published_archives(
        root / "artifacts" / str(project_id) / "tiles" / generation.data_generation
    )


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
    root: Path, pid: ProjectId, generation: MapGeneration, cached: dict[str, Any]
) -> bool:
    """The manifest route's coverage check: ``cached`` against the disk."""
    return tile_coverage_matches(
        cached, _published_tile_archives(root, pid, generation)
    )


def _publish_revision_of(
    directory: Path, revision: str, *, current: bool = True
) -> None:
    """A revisioned archive; ``current`` points the layer at it."""
    (directory / f"sample_point.{revision}.pmtiles").write_bytes(b"PMTiles\x03")
    if current:
        (directory / "sample_point.revision").write_text(revision)


def test_manifest_frozen_before_an_archive_landed_is_rejected(
    tmp_path: Path, generation: MapGeneration
) -> None:
    """The Rome failure: cached mid-build, network published afterwards."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(tmp_path, pid, generation)
    for slug in ("sample_point", "network"):
        (directory / f"{slug}.pmtiles").write_bytes(b"PMTiles\x03")

    stale = _cached("sample_point")

    assert not _coverage_ok(tmp_path, pid, generation, stale)
    assert _coverage_ok(tmp_path, pid, generation, _cached("sample_point", "network"))


def test_manifest_advertising_a_deleted_archive_is_rejected(
    tmp_path: Path, generation: MapGeneration
) -> None:
    """The reverse case — every tile request would 404 against a retired
    generation whose files were reclaimed."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(tmp_path, pid, generation)
    (directory / "sample_point.pmtiles").write_bytes(b"PMTiles\x03")

    assert not _coverage_ok(
        tmp_path, pid, generation, _cached("sample_point", "network")
    )


def test_staged_temps_and_a_missing_directory_are_not_published_archives(
    tmp_path: Path, generation: MapGeneration
) -> None:
    """A build in flight stages ``.slug-<uuid>.pmtiles`` next to the published
    ones; counting those would call a half-written archive published."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(tmp_path, pid, generation)
    (directory / "sample_point.pmtiles").write_bytes(b"PMTiles\x03")
    (directory / ".network-1234.pmtiles").write_bytes(b"partial")
    (directory / ".sample_point-9999.native.pmtiles").write_bytes(b"partial")

    assert _published_tile_archives(tmp_path, pid, generation) == {"sample_point": None}

    missing = MapGeneration(
        config_hash="c" * 64, apply_run_id=uuid4(), schema_version="d" * 12
    )
    assert _published_tile_archives(tmp_path, pid, missing) == {}
    assert _coverage_ok(tmp_path, pid, missing, _cached())


def test_manifest_naming_a_superseded_revision_is_rejected(
    tmp_path: Path, generation: MapGeneration
) -> None:
    """Same generation, republished archive: only the revision tells the cache
    its manifest is stale."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(tmp_path, pid, generation)
    _publish_revision_of(directory, "a" * 12)
    assert _coverage_ok(tmp_path, pid, generation, _cached(sample_point="a" * 12))

    _publish_revision_of(directory, "b" * 12)  # both stay on disk; b is current

    assert not _coverage_ok(tmp_path, pid, generation, _cached(sample_point="a" * 12))
    assert _coverage_ok(tmp_path, pid, generation, _cached(sample_point="b" * 12))
    # A manifest cached before any revision existed names the plain archive.
    assert not _coverage_ok(tmp_path, pid, generation, _cached("sample_point"))


def test_a_revision_counts_only_while_its_archive_exists(
    tmp_path: Path, generation: MapGeneration
) -> None:
    """A pointer is a claim; the file is the proof. An unreadable pointer, or one
    naming a pruned or never-published file, publishes nothing."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(tmp_path, pid, generation)
    (directory / "sample_point.revision").write_text("c" * 12)  # no such archive
    assert _published_tile_archives(tmp_path, pid, generation) == {}

    _publish_revision_of(directory, "d" * 12, current=False)
    assert _published_tile_archives(tmp_path, pid, generation) == {}  # still unpointed

    (directory / "sample_point.revision").write_text("../escape")
    assert _published_tile_archives(tmp_path, pid, generation) == {}

    (directory / "sample_point.revision").write_text("d" * 12)
    assert _published_tile_archives(tmp_path, pid, generation) == {
        "sample_point": "d" * 12
    }


def test_cache_miss_names_the_first_check_that_fails(
    generation: MapGeneration,
) -> None:
    """no_row, then version_mismatch, shape_invalid, tile_coverage_changed."""
    hit = MaterializedLayersManifest(
        project_id="p",
        version=generation.version,
        has_data=True,
        layers=[],
        raster_keys={"population": "k"},
    ).model_dump(mode="json")
    miss = manifest_cache_miss

    assert miss(None, generation, {}) == "no_row"
    assert miss({"version": "old"}, generation, {}) == "version_mismatch"
    assert miss({**hit, "bogus": 1}, generation, {}) == "shape_invalid"
    assert miss(hit, generation, {"sample_point": None}) == "tile_coverage_changed"
    assert miss(hit, generation, {}) is None


def test_an_archive_the_build_does_not_make_is_not_compared(
    tmp_path: Path, generation: MapGeneration
) -> None:
    """A grid archive left by an older build in a reused generation directory is
    never advertised, so its presence must not miss the cache forever."""
    pid = ProjectId(uuid4())
    directory = _tiles_dir(tmp_path, pid, generation)
    (directory / "grid_cell.pmtiles").write_bytes(b"PMTiles\x03")
    (directory / "network.pmtiles").write_bytes(b"PMTiles\x03")

    assert _coverage_ok(tmp_path, pid, generation, _cached("network"))
    assert not _coverage_ok(tmp_path, pid, generation, _cached())


class _Store:
    """The stored manifest of every project, as the global backend keeps it."""

    def __init__(self) -> None:
        self.rows: dict[Any, dict[str, Any]] = {}
        self.project_layers_manifest = self

    def get(self, project_id: Any) -> dict[str, Any] | None:
        return self.rows.get(project_id)

    def put(self, *, project_id: Any, version: str, manifest_json: Any) -> None:
        self.rows[project_id] = manifest_json


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The thread of each build, which takes long enough for others to arrive."""
    threads: list[int] = []

    def build(project_backend: Any, **kwargs: Any) -> MaterializedLayersManifest:
        threads.append(threading.get_ident())
        time.sleep(0.1)
        return MaterializedLayersManifest(
            project_id=str(kwargs["project_id"]),
            version=kwargs["generation"].version,
            has_data=True,
            layers=[],
            composites=sorted(kwargs["composites"]),
        )

    monkeypatch.setattr(layers_service, "build_layers_manifest", build)
    return threads


def test_a_missing_manifest_asked_for_at_once_is_built_once(
    tmp_path: Path, generation: MapGeneration, builds: list[int]
) -> None:
    store, pid = _Store(), ProjectId(uuid4())
    start = threading.Barrier(8)

    def ask() -> MaterializedLayersManifest | None:
        start.wait()
        return materialized_manifest(
            store,  # type: ignore[arg-type]
            pid,
            generation,
            artifact_root=tmp_path,
            open_project=lambda: SimpleNamespace(),  # type: ignore[arg-type, return-value]
        )

    with ThreadPoolExecutor(8) as pool:
        answers = [future.result() for future in [pool.submit(ask) for _ in range(8)]]

    assert len(builds) == 1
    assert all(
        answer is not None and answer.version == generation.version
        for answer in answers
    )


def test_a_project_that_cannot_be_opened_is_served_what_is_stored(
    tmp_path: Path,
    generation: MapGeneration,
    builds: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing before the first build; after it the stored manifest, also when it
    lacks a composite written since. It is rebuilt once the project can be opened."""
    store, pid = _Store(), ProjectId(uuid4())

    def read(*, busy: bool) -> MaterializedLayersManifest | None:
        return materialized_manifest(
            store,  # type: ignore[arg-type]
            pid,
            generation,
            artifact_root=tmp_path,
            open_project=lambda: None if busy else SimpleNamespace(),  # type: ignore[arg-type, return-value]
        )

    assert read(busy=True) is None
    assert read(busy=False) is not None

    monkeypatch.setattr(layers_service, "published_composites", lambda _: {"new"})
    stored = read(busy=True)
    assert stored is not None and stored.composites == []
    assert len(builds) == 1

    rebuilt = read(busy=False)
    assert rebuilt is not None and rebuilt.composites == ["new"]
    assert len(builds) == 2


def test_a_run_that_starts_while_a_request_waits_is_not_read_over(
    tmp_path: Path,
    generation: MapGeneration,
    builds: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whether the project can be read is asked after the wait for another build."""
    store, pid = _Store(), ProjectId(uuid4())
    free = [True]
    opening = threading.Event()

    def fails() -> Any:
        opening.set()
        time.sleep(0.2)  # the other request is waiting by now
        free[0] = False  # a run takes the project
        raise RuntimeError("the build failed")

    def ask(open_project: Any) -> MaterializedLayersManifest | None:
        return materialized_manifest(
            store,  # type: ignore[arg-type]
            pid,
            generation,
            artifact_root=tmp_path,
            open_project=open_project,
        )

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(ask, fails)
        assert opening.wait(5)
        second = pool.submit(ask, lambda: SimpleNamespace() if free[0] else None)
        with pytest.raises(RuntimeError):
            first.result()
        assert second.result() is None

    assert builds == [] and store.rows == {}
