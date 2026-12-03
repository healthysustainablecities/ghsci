"""A geometry kept as a feature attribute is not a GeoJSON property."""

from __future__ import annotations

import pytest

from ghsci.loaders.builtins.open_space import PUBLIC_GEOMETRY_KEY
from ghsci.storage._geojson import drawable_properties

pytestmark = pytest.mark.unit


def test_a_kept_geometry_is_left_out_of_the_properties() -> None:
    attributes = {"area_ha": 2.0, PUBLIC_GEOMETRY_KEY: "0103"}
    assert drawable_properties(attributes) == {"area_ha": 2.0}
