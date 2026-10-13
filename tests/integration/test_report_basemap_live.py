"""Tier 4 (network-gated) — the default imagery source answers: a small window
of Copernicus Sentinel-2 over Las Palmas from Earth Search, one clear day,
frozen as the report freezes it."""

from __future__ import annotations

import os

import pytest

from ghsci.reports.basemap import freeze, zoom_for
from ghsci.settings.deployment import COPERNICUS_SENTINEL2

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(
        not os.environ.get("GHSCI_NET_TESTS"),
        reason="searches Earth Search and reads Sentinel-2 scenes on AWS; "
        "set GHSCI_NET_TESTS=1 to run",
    ),
]


def test_copernicus_sentinel2_is_frozen() -> None:
    window = (1812000.0, 980000.0, 1814000.0, 982000.0)  # 2 km of Las Palmas
    basemap, item = freeze(COPERNICUS_SENTINEL2, window, "EPSG:5635", greyscale=False)
    assert basemap.jpeg.startswith(b"\xff\xd8")
    assert basemap.attribution.startswith(
        "Contains modified Copernicus Sentinel data 20"
    )
    assert item["properties"]["ghsci:zoom"] == zoom_for(window, "EPSG:5635", 14) == 14
    assert item["properties"]["proj:shape"][0] > 100
    assert any(link["rel"] == "derived_from" for link in item["links"])
