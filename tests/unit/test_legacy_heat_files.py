"""The legacy heat method's one large file, kept once per machine
(``ghsci.loaders.builtins._legacy_heat_files``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ghsci.loaders.builtins import _legacy_heat_files as files
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit


@pytest.fixture
def downloads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    def download(url: str, dest: Path, **_: Any) -> None:
        asked.append(url)
        dest.write_bytes(b"zip %d" % len(asked))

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


def test_a_repair_downloads_nothing_and_fresh_sources_download_again(
    tmp_path: Path, downloads: list[str]
) -> None:
    files.water_polygons(_context(tmp_path))
    files.water_polygons(_context(tmp_path).model_copy(update={"force_refresh": True}))
    assert len(downloads) == 1
    files.water_polygons(
        _context(tmp_path).model_copy(update={"source_update_mode": "force_redownload"})
    )
    assert len(downloads) == 2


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
    files.water_polygons(
        _context(tmp_path).model_copy(update={"source_update_mode": "force_redownload"})
    )
    assert files.water_identity(_context(tmp_path))[1] != first
