"""Horizontal reprojection keeps geometry structure and Z ordinates."""

import numpy as np
import pytest
import shapely

from ghsci.spatial.geo import reproject, reproject_many


@pytest.mark.parametrize("destination", ["EPSG:4326", "EPSG:3857"])
def test_reproject_many_preserves_dimensions(destination: str) -> None:
    original = [shapely.Point(1, 2), shapely.Point(1, 2, 37), shapely.Point(), None]
    result = reproject_many(original, src_crs="EPSG:4326", dst_crs=destination)
    assert not result[0].has_z
    assert result[1].has_z and result[1].z == 37
    assert result[2].is_empty and result[3] is None
    assert shapely.equals_exact(
        result[:2],
        [reproject(g, src_crs="EPSG:4326", dst_crs=destination) for g in original[:2]],
        tolerance=1e-9,
    ).all()
    assert original[0].x == 1 and original[1].z == 37


def test_reproject_empty_array() -> None:
    assert (
        reproject_many(
            np.array([], dtype=object), src_crs="EPSG:4326", dst_crs="EPSG:3857"
        ).size
        == 0
    )
