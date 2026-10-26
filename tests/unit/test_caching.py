"""Tier 2 — the `cachelib` glue (`ghsci.caching`).

Covers the only custom code: namespace→backend selection, the NullCache
fallback (no deployment / disabled), file persistence, and the fail-open
wrapper. The backends themselves are `cachelib`'s and are not re-tested; the
map tile store has its own tests (`tests/unit/storage/test_sqlite_tile_store.py`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from cachelib import FileSystemCache, SimpleCache

from ghsci.caching import _FailOpen, get_cache
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.sqlite.tile_cache import SqliteTileStore, open_map_tile_cache


def _deployment(tmp_path: Path, **cache_overrides: Any) -> DeploymentConfig:
    return DeploymentConfig(cache={"dir": str(tmp_path / "cache"), **cache_overrides})


@pytest.mark.unit
def test_no_deployment_is_nullcache() -> None:
    cache = get_cache("geocoding")  # no deployment bound (e.g. tests)
    assert cache.set("k", {"v": 1}) in (True, False)
    assert cache.get("k") is None  # NullCache never stores


@pytest.mark.unit
def test_disabled_is_nullcache(tmp_path: Path) -> None:
    cache = get_cache("geocoding", _deployment(tmp_path, enabled=False))
    cache.set("k", {"v": 1})
    assert cache.get("k") is None


@pytest.mark.unit
def test_file_backend_persists_across_calls(tmp_path: Path) -> None:
    deployment = _deployment(tmp_path)
    get_cache("geocoding", deployment).set("turin", {"osm_id": 1})
    # A fresh cache instance over the same configured dir still sees it.
    assert get_cache("geocoding", deployment).get("turin") == {"osm_id": 1}
    assert (tmp_path / "cache" / "geocoding").is_dir()


@pytest.mark.unit
def test_a_file_backend_is_built_once_per_directory(tmp_path: Path) -> None:
    """Constructing a ``FileSystemCache`` enumerates the whole cache directory
    to seed its file count, and ``region_preview`` resolves its cache on every
    request — so rebuilding it per call re-listed a directory bounded at 2048
    entries, at a cost that grew as the cache filled."""
    deployment = _deployment(tmp_path)

    first = get_cache("geocoding", deployment)
    second = get_cache("geocoding", deployment)

    assert first._backend is second._backend  # noqa: SLF001 — the point of the test


@pytest.mark.unit
def test_separate_cache_directories_get_separate_backends(tmp_path: Path) -> None:
    """The memo is keyed on the resolved directory, not the namespace alone —
    two deployments must not share one another's cache."""
    one = get_cache("geocoding", _deployment(tmp_path / "a"))
    two = get_cache("geocoding", _deployment(tmp_path / "b"))

    assert one._backend is not two._backend  # noqa: SLF001


@pytest.mark.unit
def test_memory_namespace_does_not_touch_disk(tmp_path: Path) -> None:
    deployment = _deployment(tmp_path)
    # 'default' policy is memory — a separate instance won't see the value and
    # no dir is created for it.
    get_cache("something_else", deployment).set("k", 1)
    assert get_cache("something_else", deployment).get("k") is None
    assert not (tmp_path / "cache" / "something_else").exists()


@pytest.mark.unit
def test_fail_open_swallows_backend_errors() -> None:
    class _Raising:
        def get(self, key: str) -> Any:
            raise OSError

        def set(self, key: str, value: Any, timeout: int | None = None) -> bool:
            raise OSError

    cache = _FailOpen(_Raising(), "test")
    assert cache.get("k") is None
    assert cache.set("k", 1) is False


@pytest.mark.unit
def test_fail_open_closes_a_backend_that_can_be_closed() -> None:
    class _Closable:
        closed = False

        def get(self, key: str) -> Any:
            return None

        def set(self, key: str, value: Any, timeout: int | None = None) -> bool:
            return True

        def close(self) -> None:
            self.closed = True

    backend = _Closable()
    _FailOpen(backend, "test").close()
    assert backend.closed
    # cachelib's backends have nothing to close.
    _FailOpen(SimpleCache(), "test").close()


@pytest.mark.unit
def test_other_file_namespaces_stay_on_cachelib(tmp_path: Path) -> None:
    cache = get_cache("geocoding", _deployment(tmp_path))
    assert isinstance(cache._backend, FileSystemCache)  # noqa: SLF001


@pytest.mark.unit
def test_map_tiles_are_stored_in_one_sqlite_database(tmp_path: Path) -> None:
    """The ``file`` backend of ``map_tiles`` is the SQLite tile store, under the
    namespace's own directory, with the namespace's entry cap."""
    deployment = _deployment(tmp_path, map_tiles={"threshold": 2})
    cache = open_map_tile_cache(deployment)
    try:
        assert isinstance(cache._backend, SqliteTileStore)  # noqa: SLF001
        assert (tmp_path / "cache" / "map_tiles" / "tiles.sqlite").is_file()
        for key in ("a", "b", "c"):
            assert cache.set(key, key.encode())
        assert [cache.get(k) for k in ("a", "b", "c")] == [None, b"b", b"c"]
    finally:
        cache.close()

    reopened = open_map_tile_cache(deployment)
    try:
        assert reopened.get("c") == b"c"
    finally:
        reopened.close()


@pytest.mark.unit
def test_get_cache_refuses_the_tile_store(tmp_path: Path) -> None:
    """The indicator code reaches ``ghsci.caching`` and so is keyed by it; the
    store stays out of that reach, and ``get_cache`` refuses to open it rather
    than hand back the cachelib directory it replaced."""
    with pytest.raises(ValueError, match="open_map_tile_cache"):
        get_cache("map_tiles", _deployment(tmp_path))


@pytest.mark.unit
def test_map_tiles_can_still_live_in_memory(tmp_path: Path) -> None:
    deployment = _deployment(tmp_path, map_tiles={"backend": "memory"})
    cache = open_map_tile_cache(deployment)
    assert isinstance(cache._backend, SimpleCache)  # noqa: SLF001
    assert not (tmp_path / "cache" / "map_tiles").exists()


@pytest.mark.unit
def test_the_map_tile_byte_budget_is_a_setting(tmp_path: Path) -> None:
    deployment = _deployment(tmp_path, map_tiles={"max_bytes": 64 * 1024 * 1024})
    assert deployment.cache.map_tiles.max_bytes == 64 * 1024 * 1024
    assert DeploymentConfig().cache.map_tiles.max_bytes == 512 * 1024 * 1024
    with pytest.raises(ValueError, match="max_bytes"):
        _deployment(tmp_path, map_tiles={"max_bytes": 1024})


@pytest.mark.unit
def test_opening_the_tile_store_removes_the_old_file_cache(tmp_path: Path) -> None:
    """The files cachelib wrote for ``map_tiles`` are never read again; the
    store's first open deletes them, and only them."""
    directory = tmp_path / "cache" / "map_tiles"
    old = FileSystemCache(str(directory), threshold=8, default_timeout=60)
    for i in range(3):
        old.set(f"tile-{i}", b"x" * 100)
    (directory / "notes.txt").write_text("not the cache's")
    assert len(list(directory.iterdir())) == 5  # three tiles, a count, the note

    cache = open_map_tile_cache(_deployment(tmp_path))
    try:
        names = sorted(path.name for path in directory.iterdir())
        assert names[0] == "notes.txt"
        assert all(name.startswith("tiles.sqlite") for name in names[1:])
    finally:
        cache.close()


@pytest.mark.unit
def test_cache_dir_derives_from_data_dir(tmp_path: Path) -> None:
    deployment = DeploymentConfig(storage={"data_dir": str(tmp_path / "d")})
    assert deployment.cache.dir == tmp_path / "d" / "cache"


@pytest.mark.unit
def test_dir_for_is_a_namespace_subdir_of_cache_dir(tmp_path: Path) -> None:
    # Single source for file-cache paths; e.g. auto-fetched population rasters
    # land in dir_for("population") (the resolver injects it as fetch_cache_dir).
    deployment = DeploymentConfig(storage={"data_dir": str(tmp_path / "d")})
    assert (
        deployment.cache.dir_for("population")
        == tmp_path / "d" / "cache" / "population"
    )


@pytest.mark.unit
def test_dir_for_honours_explicit_cache_dir(tmp_path: Path) -> None:
    # An explicit cache.dir wins over the data_dir-derived default — the
    # population fetch must follow the operator's chosen cache root.
    deployment = DeploymentConfig(
        storage={"data_dir": str(tmp_path / "d")},
        cache={"dir": str(tmp_path / "elsewhere")},
    )
    assert (
        deployment.cache.dir_for("population") == tmp_path / "elsewhere" / "population"
    )
