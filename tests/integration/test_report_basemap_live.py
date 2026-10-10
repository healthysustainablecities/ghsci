"""Tier 4 (network-gated) — the default imagery source answers: a small window
of Sentinel-2 cloudless 2025 over Las Palmas, frozen as the report freezes it."""

from __future__ import annotations

import os

import pytest

from ghsci.reports.basemap import freeze, zoom_for
from ghsci.settings.deployment import EOX_S2CLOUDLESS_2025

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(
        not os.environ.get("GHSCI_NET_TESTS"),
        reason="fetches map tiles from tiles.maps.eox.at; set GHSCI_NET_TESTS=1 to run",
    ),
]


def test_sentinel2_cloudless_2025_is_frozen() -> None:
    window = (1812000.0, 980000.0, 1814000.0, 982000.0)  # 2 km of Las Palmas
    basemap, item = freeze(EOX_S2CLOUDLESS_2025, window, "EPSG:5635", greyscale=False)
    assert basemap.jpeg.startswith(b"\xff\xd8")
    assert item["properties"]["ghsci:zoom"] == zoom_for(window, "EPSG:5635", 17) == 16
    assert item["properties"]["proj:shape"][0] > 100
