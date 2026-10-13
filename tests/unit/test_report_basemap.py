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
    EOX_S2CLOUDLESS_2025,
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
    assert DeploymentConfig().reporting.basemap == EOX_S2CLOUDLESS_2025
    monkeypatch.setenv("GHSCI_REPORTING__BASEMAP", "null")
    assert DeploymentConfig().reporting.basemap is None
    monkeypatch.setenv(
        "GHSCI_REPORTING__BASEMAP",
        '{"url": "https://tiles.example.org/{z}/{x}/{y}.png", "attribution": "A", "licence": "CC-BY-4.0"}',
    )
    assert DeploymentConfig().reporting.basemap.licence == "CC-BY-4.0"
