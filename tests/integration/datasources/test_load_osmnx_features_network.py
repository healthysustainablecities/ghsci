"""Integration tests that hit the real Overpass API via OSMnx.

These tests are *slow* and require an active Internet connection. They are
skipped automatically when no network is detected or when the pytest command
isn't executed with the `--run-network` option.
"""

from __future__ import annotations

import socket
from typing import Tuple

import geopandas as gpd
import pytest

import ghsci.spatial.datasources.loaders as loaders


def _has_internet(host: str = "overpass-api.de") -> bool:  # simple DNS check
    try:
        socket.gethostbyname(host)
        return True
    except socket.gaierror:
        return False


# -----------------------------------------------------------------------------
# Pytest hooks / markers
# -----------------------------------------------------------------------------


def pytest_addoption(parser):
    parser.addoption(
        "--run-network",
        action="store_true",
        default=False,
        help="run tests that require external network access (Overpass API)",
    )


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-network"):
        return  # user asked to run them; do nothing

    skip_net = pytest.mark.skip(reason="need --run-network option to run")
    for item in items:
        if "network" in item.keywords:
            item.add_marker(skip_net)


# -----------------------------------------------------------------------------
# Tests
# -----------------------------------------------------------------------------


@pytest.mark.network  # custom marker recognised by collection hook above
@pytest.mark.skipif(not _has_internet(), reason="No internet connection")
def test_load_place_real_overpass():
    """Ensure we get *some* data for a well-known small place (Monaco)."""
    gdf: gpd.GeoDataFrame = loaders.load_osmnx_features(
        place="Monaco",
        tags={"amenity": True},
    )
    assert len(gdf) > 0
    assert gdf.crs is not None


@pytest.mark.network
@pytest.mark.skipif(not _has_internet(), reason="No internet connection")
def test_load_bbox_real_overpass():
    """Tiny bbox around central Turin (should return at least a handful features)."""
    # ultra-small bbox (~100 m²) inside Turin to minimise Overpass response time
    bbox: Tuple[float, float, float, float] = (7.688, 45.066, 7.689, 45.067)
    gdf = loaders.load_osmnx_features(
        bounds=bbox,
        tags={"highway": True},
    )
    assert len(gdf) > 0
    assert gdf.crs is not None
