import logging
import pytest

from ghsci.spatial.utils.population import load_ghs_pop

def test_load_ghs_pop_small_area():
    """Basic smoke test for a small bounding box."""
    logging.basicConfig(level=logging.INFO)
    bounds = (12.4, 41.8, 12.5, 41.9)
    da = load_ghs_pop(geometry=bounds, crs="EPSG:4326")  # Using defaults: year=2025, resolution="3ss"
    # Should return a DataArray with at least one cell in each dimension
    assert hasattr(da, 'shape')
    assert da.shape[0] > 0 and da.shape[1] > 0
