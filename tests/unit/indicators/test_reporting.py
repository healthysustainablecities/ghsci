from __future__ import annotations

import numpy as np
import geopandas as gpd
from shapely.geometry import box

from ghsci.spatial.reporting import aggregate, summary


def _make_gdf(vals, crs="EPSG:4326"):
    geoms = [box(0, 0, 1, 1), box(1, 0, 2, 1)]
    return gpd.GeoDataFrame({
        'unit_id': ["u0", "u1"],
        'a': np.array(vals, dtype=float),
        'b': np.array(vals, dtype=float) * 2,
        'geometry': geoms,
    }, crs=crs)


def test_reporting_aggregate_mean():
    A = _make_gdf([1.0, 3.0])
    B = _make_gdf([3.0, 5.0])
    out = aggregate({'A': A, 'B': B}, on='unit_id', method='mean')
    # Each indicator collapsed to a single vector per row by mean, then averaged across indicators
    # For row0: mean([mean([1,2]), mean([3,6])]) = mean([1.5, 4.5]) = 3.0
    # For row1: mean([mean([3,6]), mean([5,10])]) = mean([4.5, 7.5]) = 6.0
    assert np.allclose(out['aggregated_value'].values, np.array([3.0, 6.0]))


def test_reporting_summary():
    gdf = _make_gdf([2.0, 4.0])
    stats = summary(gdf)
    assert 'a' in stats and 'b' in stats
    assert 'mean' in stats['a'] and 'max' in stats['a']


