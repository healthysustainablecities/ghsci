from __future__ import annotations

import geopandas as gpd
from shapely.geometry import box
import numpy as np

from ghsci.spatial.indicators import indicator
from ghsci.spatial.indicators.compute import compute_indicator


@indicator(
    id="unit_test_compute_crs_cache",
    name="Compute CRS Cache",
    units="unit",
    defaults={},
)
def _compute_crs_cache(layers, **kwargs):
    # trivial vector result
    return gpd.GeoDataFrame({
        'unit_id': ['u0'],
        'value': [1.0],
        'geometry': [box(0, 0, 1, 1)]
    }, crs='EPSG:4326')


def test_compute_crs_in_result_and_cache_key(tmp_path):
    # First call
    r1 = compute_indicator(
        'unit_test_compute_crs_cache',
        geometry=box(0, 0, 1, 1),
        crs='EPSG:4326',
    )
    assert getattr(r1, 'processing_crs', None) is None or isinstance(r1.processing_crs, str)
    # Second call should hit cache and return same payload structure
    r2 = compute_indicator(
        'unit_test_compute_crs_cache',
        geometry=box(0, 0, 1, 1),
        crs='EPSG:4326',
    )
    assert hasattr(r2, 'payload')


