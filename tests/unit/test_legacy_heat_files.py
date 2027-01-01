"""The legacy heat method's one large file, kept once per machine
(``ghsci.loaders.builtins._legacy_heat_files``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ghsci.loaders.builtins import _legacy_heat_files as files
from tests._support import sentinel2 as s2
from tests._support.legacy_heat_offline import water_archive

pytestmark = pytest.mark.unit


@pytest.fixture
def downloads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    def download(url: str, dest: Path, **_: Any) -> None:
        asked.append(url)
        water_archive(dest, b"zip %d" % len(asked))

    monkeypatch.setattr(files, "download_to_file", download)
    return asked


def _context(tmp_path: Path) -> Any:
    return s2.context(
        tmp_path, cache_dir=tmp_path / "cache", cache_catalog_path=tmp_path / "c.sqlite"
    )


def test_the_water_polygons_are_downloaded_once(
    tmp_path: Path, downloads: list[str]
) -> None:
    context = _context(tmp_path)
    path, _ = files.water_polygons(context)
    again, _ = files.water_polygons(_context(tmp_path))
    assert downloads == [files.WATER_URL]
    assert path == again
    assert path.startswith("/vsizip/") and path.endswith(
        "water-polygons-split-4326.zip/water-polygons-split-4326/water_polygons.shp"
    )
    assert str(tmp_path / "cache") in path
    assert Path(path.removeprefix("/vsizip/").split(".zip")[0] + ".zip").is_file()


def test_a_run_reads_the_kept_copy_even_when_fresh_sources_are_asked(
    tmp_path: Path, downloads: list[str]
) -> None:
    """Fresh sources are downloaded when the source is resolved (``water_source``);
    the run then reads that copy: a second 864 MB download could hand it other bytes
    than the pin's."""
    files.water_polygons(_context(tmp_path))
    files.water_polygons(_context(tmp_path).model_copy(update={"force_refresh": True}))
    files.water_polygons(
        _context(tmp_path).model_copy(update={"source_update_mode": "force_redownload"})
    )
    assert len(downloads) == 1


def _fresh(tmp_path: Path) -> None:
    """What resolving the source does when fresh sources are asked."""
    files.water_polygons_at(
        tmp_path / "cache" / files.KIND,
        cache_enabled=True,
        cache_catalog_path=tmp_path / "c.sqlite",
        force=True,
    )


def test_the_water_polygons_come_with_their_day(
    tmp_path: Path, downloads: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file has no version and changes daily: the day it was downloaded is what a
    run can say about it, and it is that day on every later run."""
    monkeypatch.setattr(files, "_today", lambda: "2026-11-18")
    assert files.water_polygons(_context(tmp_path))[1] == "2026-11-18"
    monkeypatch.setattr(files, "_today", lambda: "2026-12-01")
    assert files.water_polygons(_context(tmp_path))[1] == "2026-11-18"


def test_water_identity_names_the_download(
    tmp_path: Path, downloads: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pin: the same kept bytes give the same identity; bytes downloaded again
    (other bytes, same day) give another."""
    monkeypatch.setattr(files, "_today", lambda: "2026-11-18")
    path, first = files.water_identity(_context(tmp_path))
    assert path == files.water_polygons(_context(tmp_path))[0]
    assert files.water_identity(_context(tmp_path))[1] == first
    _fresh(tmp_path)
    assert files.water_identity(_context(tmp_path))[1] != first


@pytest.mark.parametrize("damage", ["truncated", "crc", "interrupted"])
def test_failed_build_never_publishes_and_retry_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    from zipfile import BadZipFile

    def broken(url: str, dest: Path, **kwargs: Any) -> None:
        water_archive(dest, b"testdata")
        if damage == "interrupted":
            raise OSError("connection lost")
        data = dest.read_bytes()
        dest.write_bytes(
            data[:-32]
            if damage == "truncated"
            else data.replace(b"testdata", b"damaged!")
        )

    context = _context(tmp_path)
    monkeypatch.setattr(files, "download_to_file", broken)
    with pytest.raises((BadZipFile, OSError)):
        files.water_polygons(context)
    assert not list(tmp_path.rglob("*.zip"))
    monkeypatch.setattr(
        files, "download_to_file", lambda url, dest, **kw: water_archive(dest)
    )
    assert files.water_polygons(context) == files.water_polygons(context)


def test_concurrent_projects_share_one_transfer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    barrier = threading.Barrier(2, timeout=10)
    transfers = []

    def download(url: str, dest: Path, **kwargs: Any) -> None:
        transfers.append(url)
        water_archive(dest, b"testdata")

    def acquire() -> tuple[str, str]:
        context = _context(tmp_path)
        barrier.wait()
        return files.water_polygons(context)

    monkeypatch.setattr(files, "download_to_file", download)
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(acquire), pool.submit(acquire)
        assert a.result() == b.result()
    assert transfers == [files.WATER_URL]


def test_cancellation_during_retry_backoff_prevents_a_second_transfer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from ghsci._abort import IndicatorAbortedError, bind_abort_check

    attempts = []

    def interrupted(*args: Any, **kw: Any) -> None:
        attempts.append(1)
        raise httpx.ReadError("interrupted")

    monkeypatch.setattr(files, "download_to_file", interrupted)
    with bind_abort_check(lambda: bool(attempts)), pytest.raises(IndicatorAbortedError):
        files.water_polygons(_context(tmp_path))
    assert len(attempts) == 1
