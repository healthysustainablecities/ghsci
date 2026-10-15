"""Tier 1 — a zip of feeds: no ``stops.txt`` of its own, one GTFS zip per mode
inside (Melbourne's PTV). Every reader treats it as its feeds: the loader, the
day pick, the full check; the quick check leaves it for the Add."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from shapely.geometry import shape

from ghsci.bundled_data import (
    LAS_PALMAS_GTFS_ZIP,
    LAS_PALMAS_REGION_GEOJSON,
    bundled_data_locator,
    resolve_source_locator,
)
from ghsci.loaders import _download
from ghsci.loaders._download import RangesUnsupported
from ghsci.loaders.builtins._gtfs_check import full_check, quick_check
from ghsci.loaders.builtins._gtfs_days import feed_profile
from ghsci.loaders.builtins._gtfs_fetch import GtfsFeedRefused, gtfs_parts
from ghsci.loaders.builtins.gtfs import GtfsLoader, GtfsLoaderParams

pytestmark = pytest.mark.unit

FEED = Path(resolve_source_locator(bundled_data_locator(LAS_PALMAS_GTFS_ZIP)))
AREA = shape(
    json.loads(
        Path(
            resolve_source_locator(bundled_data_locator(LAS_PALMAS_REGION_GEOJSON))
        ).read_text()
    )["features"][0]["geometry"]
)
PARAMS = dict(
    headway_model="legacy",
    representative_date="20230419",
    time_window={"start": "07:00:00", "end": "19:00:00"},
)


def _other_copy() -> bytes:
    """The bundled feed as another file (one more member): another feed id."""
    out = io.BytesIO()
    with zipfile.ZipFile(FEED) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            dst.writestr(info, src.read(info))
        dst.writestr("notes.txt", "another mode")
    return out.getvalue()


def _zip_of_feeds(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("2/google_transit.zip", FEED.read_bytes())
        zf.writestr("3/google_transit.zip", _other_copy())
        zf.writestr("readme.txt", "one feed per mode")
    return path


def _served(path: Path) -> int:
    params = GtfsLoaderParams(
        feature_type_id=str(uuid4()), feed_paths=[str(path)], **PARAMS
    )
    return sum(1 for _ in GtfsLoader()._load_and_compute(params, AREA))


def test_the_loader_measures_every_feed_inside(tmp_path: Path) -> None:
    one = _served(FEED)
    assert one > 0
    assert _served(_zip_of_feeds(tmp_path / "ptv.zip")) == 2 * one


def test_the_days_are_picked_from_every_feed_inside(tmp_path: Path) -> None:
    nested = feed_profile(_zip_of_feeds(tmp_path / "ptv.zip"))
    assert nested == {day: 2 * n for day, n in feed_profile(FEED).items()}


def test_the_full_check_adds_up_its_feeds(tmp_path: Path) -> None:
    params = GtfsLoaderParams(feature_type_id="check", feed_paths=["x"], **PARAMS)
    one = full_check(FEED, AREA, params, dataset_id=None)
    both = full_check(
        _zip_of_feeds(tmp_path / "ptv.zip"), AREA, params, dataset_id=None
    )
    assert both.stops_in_area == 2 * (one.stops_in_area or 0)
    assert both.served_stops_in_area == 2 * one.served_stops_in_area
    assert both.modes == one.modes and both.service == one.service
    assert both.stops_crc is None


def test_the_quick_check_leaves_a_zip_of_feeds_for_the_add(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_download, "_resolve", lambda host: ["93.184.216.34"])
    blob = _zip_of_feeds(tmp_path / "ptv.zip").read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        start, end = (
            int(x) for x in request.headers["range"].removeprefix("bytes=").split("-")
        )
        end = min(end, len(blob) - 1)
        return httpx.Response(
            206,
            content=blob[start : end + 1],
            headers={"Content-Range": f"bytes {start}-{end}/{len(blob)}"},
        )

    with pytest.raises(RangesUnsupported):
        quick_check(
            "https://feeds.example/ptv.zip",
            AREA,
            transport=httpx.MockTransport(handler),
        )


def test_a_plain_feed_is_its_own_only_part() -> None:
    with gtfs_parts(FEED) as parts:
        assert parts == [FEED]


def test_inner_zips_without_a_timetable_are_left_out(tmp_path: Path) -> None:
    path = tmp_path / "f.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("2/google_transit.zip", FEED.read_bytes())
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w") as other:
            other.writestr("shapes.txt", "shape_id\n")
        zf.writestr("maps.zip", inner.getvalue())
    with gtfs_parts(path) as parts:
        assert len(parts) == 1
        kept = parts[0]
        assert kept.read_bytes() == FEED.read_bytes()
    assert not kept.exists()  # gone with the block


def test_a_zip_of_feeds_too_large_in_all_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.loaders.builtins import _gtfs_fetch

    monkeypatch.setattr(_gtfs_fetch, "_MAX_FEED_DOWNLOAD_BYTES", 1000)
    with (
        pytest.raises(GtfsFeedRefused),
        gtfs_parts(_zip_of_feeds(tmp_path / "ptv.zip")),
    ):
        pass


def test_a_bad_outer_zip_is_refused_before_anything_is_extracted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loader reads a fetched feed through gtfs_parts: the outer zip gets the
    same size and ratio check as any feed, before one inner zip is written."""
    from ghsci.loaders.builtins import _gtfs_fetch

    path = tmp_path / "bomb.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("2/google_transit.zip", b"\0" * 4 * 2**20)  # ~1000x
    extracted: list[Any] = []
    monkeypatch.setattr(
        _gtfs_fetch.shutil, "copyfileobj", lambda *a, **k: extracted.append(a)
    )
    with pytest.raises(GtfsFeedRefused), gtfs_parts(path):
        pass
    assert extracted == []


def test_the_feeds_inside_unpack_to_no_more_than_one_feed_may(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.loaders.builtins import _gtfs_fetch

    with zipfile.ZipFile(FEED) as zf:
        one = sum(m.file_size for m in zf.infolist())
    # Each feed alone is within the limit; the two together are not.
    monkeypatch.setattr(_gtfs_fetch, "_MAX_FEED_UNZIPPED_BYTES", int(1.5 * one))
    with (
        pytest.raises(GtfsFeedRefused, match="in all"),
        gtfs_parts(_zip_of_feeds(tmp_path / "ptv.zip")),
    ):
        pass
