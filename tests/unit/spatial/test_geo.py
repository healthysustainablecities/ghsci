"""The shared CRS transformer cache (``ghsci.spatial.geo``)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from rasterio.crs import CRS

from ghsci.spatial.geo import transformer

pytestmark = pytest.mark.unit


def test_one_transformer_per_crs_pair_and_thread() -> None:
    """A pyproj ``Transformer`` is not safe to share between threads: each thread
    builds its own once, and reuses it."""
    here = transformer("EPSG:4326", "EPSG:3857")
    assert transformer("EPSG:4326", "EPSG:3857") is here
    with ThreadPoolExecutor(1) as pool:
        there = pool.submit(transformer, "EPSG:4326", "EPSG:3857").result()
    assert there is not here


def test_a_crs_object_is_keyed_by_its_wkt() -> None:
    crs = CRS.from_epsg(32628)
    assert transformer(crs, "EPSG:4326") is transformer(
        CRS.from_wkt(crs.to_wkt()), "EPSG:4326"
    )
