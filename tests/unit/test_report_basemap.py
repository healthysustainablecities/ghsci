"""Tier 2 — the maps' imagery, frozen from a local image (no network here; the
live source has a network-gated test in tests/integration)."""

from __future__ import annotations

import hashlib
import socket
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from ghsci.reports.basemap import BasemapUnavailable, freeze, zoom_for
from ghsci.settings.deployment import (
    COPERNICUS_SENTINEL2,
    BasemapSource,
    DeploymentConfig,
)
from tests._support.reports import imagery_file

pytestmark = pytest.mark.unit

# legacy's Las Palmas map windows (EPSG:5635): the grid maps and the study region
GRID = (1809724.0170855112, 976930.2308103056, 1821124.0170855112, 989530.2308103056)
REGION = (1803302.3900411308, 976949.6520083887, 1823028.944211262, 989713.892942003)


def _pixels(jpeg: bytes) -> np.ndarray:
    import warnings

    import rasterio
    from rasterio.errors import NotGeoreferencedWarning

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NotGeoreferencedWarning)  # a plain JPEG
        with rasterio.MemoryFile(jpeg) as memory, memory.open() as dataset:
            return dataset.read()


def test_zoom_is_contextilys_plus_one() -> None:
    """Legacy's Las Palmas maps were drawn on level 14, its study region on 13."""
    assert zoom_for(GRID, "EPSG:5635", 17) == 14
    assert zoom_for(REGION, "EPSG:5635", 17) == 13
    small = (GRID[0], GRID[1], GRID[0] + 300, GRID[1] + 300)
    assert (
        zoom_for(small, "EPSG:5635", 17) == 17
    )  # capped at the source's deepest level


def test_frozen_imagery_is_legacys_grey_at_70_percent(tmp_path: Path) -> None:
    extent = (0.0, 0.0, 8000.0, 6000.0)
    source = BasemapSource(
        url=str(imagery_file(tmp_path / "i.tif", (-500, -500, 8500, 6500))),
        attribution="Imagery: made up",
        licence="CC0-1.0",
    )
    when = datetime(2026, 10, 5, tzinfo=UTC)
    grey, item = freeze(source, extent, "EPSG:5635", greyscale=True, fetched_at=when)
    again, _ = freeze(source, extent, "EPSG:5635", greyscale=True, fetched_at=when)
    assert grey.jpeg == again.jpeg  # the same pixels give the same bytes
    pixels = _pixels(grey.jpeg)
    assert pixels.shape[0] == 1
    # 0.7 x grey + 0.3 x white: never darker than 77 (black at 70% over white)
    assert pixels.min() >= 70 and pixels.max() <= 255
    colour = _pixels(freeze(source, extent, "EPSG:5635", greyscale=False)[0].jpeg)
    assert colour.shape[0] == 3
    assert (
        colour[0, :, -5:].mean() > colour[0, :, :5].mean() + 100
    )  # red rises eastwards
    assert grey.attribution == "Imagery: made up"
    assert item["properties"]["license"] == "CC0-1.0"
    assert item["properties"]["proj:code"] == "EPSG:5635"
    assert item["properties"]["datetime"] == "2026-10-05T00:00:00Z"
    assert (
        item["assets"]["image"]["file:checksum"]
        == "1220" + hashlib.sha256(grey.jpeg).hexdigest()
    )
    west, south, east, north = item["bbox"]
    assert west < east and south < north


def test_imagery_that_cannot_be_read_is_unavailable(tmp_path: Path) -> None:
    missing = BasemapSource(
        url=str(tmp_path / "none.tif"), attribution="x", licence="CC0-1.0"
    )
    with pytest.raises(BasemapUnavailable):
        freeze(missing, GRID, "EPSG:5635", greyscale=True)
    nowhere = BasemapSource(
        url="http://127.0.0.1:9/{z}/{x}/{y}.png", attribution="x", licence="CC0-1.0"
    )
    with pytest.raises(BasemapUnavailable):
        freeze(nowhere, GRID, "EPSG:5635", greyscale=True, timeout_s=2)


def test_a_server_that_never_answers_is_given_up_on_in_seconds() -> None:
    """The production failure: TCP connects, the TLS hello is never answered
    (lost in a path-MTU black hole). Each request gives up after the connect
    timeout, not after the 30 s request timeout."""
    with socket.socket() as silent:  # accepts connections, never reads or replies
        silent.bind(("127.0.0.1", 0))
        silent.listen(16)
        port = silent.getsockname()[1]
        source = BasemapSource(
            url=f"https://127.0.0.1:{port}/{{z}}/{{x}}/{{y}}.png",
            attribution="x",
            licence="CC0-1.0",
            max_zoom=10,
        )
        started = time.perf_counter()
        with pytest.raises(BasemapUnavailable):
            freeze(source, GRID, "EPSG:5635", greyscale=True, timeout_s=30)
        assert time.perf_counter() - started < 20


def test_the_deployment_chooses_the_imagery(monkeypatch: pytest.MonkeyPatch) -> None:
    assert DeploymentConfig().reporting.basemap == COPERNICUS_SENTINEL2
    monkeypatch.setenv("GHSCI_REPORTING__BASEMAP", "null")
    assert DeploymentConfig().reporting.basemap is None
    monkeypatch.setenv(
        "GHSCI_REPORTING__BASEMAP",
        '{"url": "https://tiles.example.org/{z}/{x}/{y}.png", "attribution": "A", "licence": "CC-BY-4.0"}',
    )
    assert DeploymentConfig().reporting.basemap.licence == "CC-BY-4.0"


# --- a STAC source: one clear day, the highest sun ----------------------------


def _scene(
    scene_id: str,
    day: str,
    href: Path,
    cloud: float,
    sun: float,
    classification: Path | None = None,
) -> dict:
    """A STAC item over the whole of Gran Canaria (CRS84), as Earth Search
    returns it."""
    assets = {"visual": {"href": str(href)}}
    if classification is not None:
        assets["scl"] = {"href": str(classification)}
    return {
        "id": scene_id,
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[-16, 27], [-15, 27], [-15, 29], [-16, 29], [-16, 27]]],
        },
        "properties": {
            "datetime": f"{day}T11:52:29.024000Z",
            "eo:cloud_cover": cloud,
            "view:sun_elevation": sun,
        },
        "assets": assets,
    }


def _classification(path: Path, cls: int) -> Path:
    """A scene classification over the map window, every pixel ``cls``."""
    import rasterio
    from rasterio.transform import from_bounds

    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=40,
        height=40,
        count=1,
        dtype="uint8",
        crs="EPSG:5635",
        transform=from_bounds(*GRID, 40, 40),
    ) as dataset:
        dataset.write(np.full((1, 40, 40), cls, dtype=np.uint8))
    return path


class _Search:
    """``httpx.post`` against a STAC API: the items, two to a page."""

    def __init__(self, items: list[dict]) -> None:
        self.items = items
        self.bodies: list[dict] = []

    def __call__(self, url: str, *, json: dict, timeout: float) -> object:
        import httpx

        self.bodies.append(json)
        start = json.get("next", 0)
        page = {"features": self.items[start : start + 2], "links": []}
        if start + 2 < len(self.items):
            page["links"].append(
                {"rel": "next", "href": url, "body": {**json, "next": start + 2}}
            )
        return httpx.Response(200, json=page, request=httpx.Request("POST", url))


STAC = BasemapSource(
    url="https://stac.example.org/v1",
    stac_collection="sentinel-2-c1-l2a",
    attribution="Contains modified Copernicus Sentinel data {year} (Sentinel-2, {date})",
    licence="other",
    licence_url="https://example.org/licence",
    max_zoom=14,
)


def test_a_stac_source_draws_one_clear_day_with_the_highest_sun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    image = imagery_file(
        tmp_path / "scene.tif",
        (GRID[0] - 500, GRID[1] - 500, GRID[2] + 500, GRID[3] + 500),
    )
    elsewhere = tmp_path / "elsewhere.tif"
    nowhere = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}
    search = _Search(
        [
            _scene("winter", "2025-12-07", elsewhere, cloud=0.0, sun=38),
            _scene("summer", "2026-06-12", image, cloud=0.4, sun=80),
            _scene("hazy", "2026-07-01", elsewhere, cloud=6.0, sun=82),
            {
                **_scene("half", "2026-06-20", elsewhere, cloud=0.0, sun=81),
                "geometry": nowhere,  # doesn't cover the window
            },
        ]
    )
    monkeypatch.setattr(httpx, "post", search)
    when = datetime(2026, 10, 13, tzinfo=UTC)
    basemap, item = freeze(STAC, GRID, "EPSG:5635", greyscale=False, fetched_at=when)

    assert len(search.bodies) == 2  # both pages read
    assert search.bodies[0]["datetime"] == "2025-10-13T00:00:00Z/2026-10-13T00:00:00Z"
    assert (
        basemap.attribution
        == "Contains modified Copernicus Sentinel data 2026 (Sentinel-2, 2026-06-12)"
    )
    assert _pixels(basemap.jpeg).shape[0] == 3  # the summer scene, read
    assert item["properties"]["datetime"] == "2026-06-12T11:52:29.024000Z"
    assert item["properties"]["created"] == "2026-10-13T00:00:00Z"
    assert item["properties"]["license"] == "other"
    assert {(link["rel"], link["href"]) for link in item["links"]} == {
        ("via", "https://stac.example.org/v1"),
        ("license", "https://example.org/licence"),
        (
            "derived_from",
            "https://stac.example.org/v1/collections/sentinel-2-c1-l2a/items/summer",
        ),
    }

    # another window of the report keeps the day the first one drew
    image.rename(elsewhere)
    again, _ = freeze(
        STAC, GRID, "EPSG:5635", greyscale=False, fetched_at=when, day="2025-12-07"
    )
    assert again.attribution.endswith("(Sentinel-2, 2025-12-07)")


def test_a_stac_source_with_no_clear_day_over_the_window_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    monkeypatch.setattr(httpx, "post", _Search([]))
    with pytest.raises(BasemapUnavailable, match="no clear day"):
        freeze(STAC, GRID, "EPSG:5635", greyscale=True)

    def unreachable(url: str, **kw: object) -> object:
        raise httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(httpx, "post", unreachable)
    with pytest.raises(BasemapUnavailable, match="timed out"):
        freeze(STAC, GRID, "EPSG:5635", greyscale=True)


def test_a_day_cloudy_over_the_window_gives_way_to_a_clear_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its tile was 0.07% cloud, all of it over the city (Las Palmas,
    2026-07-15): the window's own classification decides."""
    import httpx

    image = imagery_file(
        tmp_path / "scene.tif",
        (GRID[0] - 500, GRID[1] - 500, GRID[2] + 500, GRID[3] + 500),
    )
    cloud = _classification(tmp_path / "cloud.tif", 9)  # cloud, high probability
    clear = _classification(tmp_path / "clear.tif", 5)  # not vegetated
    search = _Search(
        [
            _scene(
                "summer", "2026-07-15", image, cloud=0.07, sun=72, classification=cloud
            ),
            _scene(
                "winter", "2025-12-07", image, cloud=0.0, sun=37, classification=clear
            ),
        ]
    )
    monkeypatch.setattr(httpx, "post", search)
    basemap, _ = freeze(STAC, GRID, "EPSG:5635", greyscale=True)
    assert basemap.attribution.endswith("(Sentinel-2, 2025-12-07)")


def test_the_days_checked_together_give_the_day_checked_one_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Six cloudy days ranked before a clear one, then a clearer one that is
    never reached: the first clear day in order is drawn, as before."""
    import httpx

    from ghsci.reports.basemap import clear_day

    image = imagery_file(
        tmp_path / "scene.tif",
        (GRID[0] - 500, GRID[1] - 500, GRID[2] + 500, GRID[3] + 500),
    )
    cloud = _classification(tmp_path / "cloud.tif", 9)
    clear = _classification(tmp_path / "clear.tif", 5)
    scenes = [
        _scene(
            f"c{i}",
            f"2026-06-{10 + i}",
            image,
            cloud=0.1,
            sun=80 - i,
            classification=cloud,
        )
        for i in range(6)
    ]
    scenes.append(
        _scene("ok", "2026-05-01", image, cloud=0.1, sun=60, classification=clear)
    )
    scenes.append(
        _scene("late", "2026-04-01", image, cloud=0.1, sun=50, classification=clear)
    )
    monkeypatch.setattr(httpx, "post", _Search(scenes))
    assert clear_day(STAC, GRID, "EPSG:5635") == "2026-05-01"
    basemap, _ = freeze(STAC, GRID, "EPSG:5635", greyscale=True)
    assert basemap.attribution.endswith("(Sentinel-2, 2026-05-01)")
