"""Population for the heat index on any squares, from any population layer
(``ghsci.loaders.builtins._heat_population``): both heat methods read it here."""

from __future__ import annotations

import inspect
from typing import Any

import numpy as np
import pytest
import shapely
from rasterio.transform import from_origin

from ghsci.imagery.ee_emulation import Points
from ghsci.imagery.legacy_grid import DEGREE_KM
from ghsci.loaders.builtins import _heat_population as population
from ghsci.spatial.geo import reproject_coordinates, reproject_many

pytestmark = pytest.mark.unit

UTM = "EPSG:32635"
#: Near Tallinn, where a square of the lattice in degrees is about half as wide as tall.
WEST, SOUTH = 370_000.0, 6_586_000.0


def _boxes(west: float, south: float, side: float, columns: int, rows: int) -> Any:
    x, y = np.meshgrid(west + side * np.arange(columns), south + side * np.arange(rows))
    return shapely.box(x, y, x + side, y + side).ravel()


def _in_degrees(metric: Any) -> list[Any]:
    return list(reproject_many(metric, src_crs=UTM, dst_crs="EPSG:4326"))


def _one(x: float, y: float) -> Points:
    """One 1 km square centred on ``(x, y)``."""
    return Points(np.array([[x]]), np.array([[y]]), UTM, 1000.0)


def test_each_point_has_its_square() -> None:
    points = Points(*np.meshgrid([500.0, 1500.0], [2500.0, 1500.0]), UTM, 1000.0)
    squares = points.squares()
    assert squares.shape == (2, 2)
    assert squares[0, 1].bounds == (1000.0, 2000.0, 2000.0, 3000.0)
    assert squares[1, 0].bounds == (0.0, 1000.0, 1000.0, 2000.0)


def test_a_cell_across_two_squares_gives_each_its_share_of_people() -> None:
    cell = shapely.box(700.0, 0.0, 1700.0, 1000.0)
    squares = _boxes(0.0, 0.0, 1000.0, 2, 1)
    people, covered = population.people_in(np.array([100.0]), [cell], squares)
    np.testing.assert_allclose(people, [30.0, 70.0])
    np.testing.assert_allclose(covered, [300_000.0, 700_000.0])


def test_density_is_people_over_the_area_cells_cover() -> None:
    """The cells cover the west half of the square, with 50 people: 100 a km² there,
    not 50 over a square the population layer does not wholly reach."""
    half = _boxes(WEST, SOUTH, 500.0, 1, 2)
    found = population.density_on(
        np.array([25.0, 25.0]),
        _in_degrees(half),
        {"cells": _one(WEST + 500, SOUTH + 500)},
        UTM,
    )
    value, mask = found["cells"]
    assert value[0, 0] == pytest.approx(100.0, rel=1e-6)
    assert mask[0, 0] == 1.0


def test_a_square_no_cell_touches_has_no_density() -> None:
    cells = _boxes(WEST, SOUTH, 500.0, 2, 2)
    far = _one(WEST + 5500, SOUTH + 500)
    value, mask = population.density_on(
        np.full(4, 25.0), _in_degrees(cells), {"cells": far}, UTM
    )["cells"]
    assert np.isnan(value[0, 0])
    assert mask[0, 0] == 0.0


def test_the_lattice_in_degrees_divides_by_its_true_area() -> None:
    """A hundred people a km² everywhere is a hundred on both grids, although a square
    of the lattice in degrees is about half a km² here."""
    cells = _boxes(WEST, SOUTH, 250.0, 16, 16)
    metric = Points(
        *np.meshgrid(WEST + 1500 + 1000 * np.arange(2), SOUTH + 1500.0), UTM, 1000.0
    )
    lon, lat = reproject_coordinates(
        np.array([WEST + 2000.0]),
        np.array([SOUTH + 2000.0]),
        src_crs=UTM,
        dst_crs="EPSG:4326",
    )
    degrees = Points(
        *np.meshgrid(lon[0] + DEGREE_KM * np.arange(2), lat), "EPSG:4326", DEGREE_KM
    )
    found = population.density_on(
        np.full(256, 6.25),
        _in_degrees(cells),
        {"cells": metric, "lattice": degrees},
        UTM,
    )
    for name in ("cells", "lattice"):
        value, mask = found[name]
        np.testing.assert_allclose(value, 100.0, atol=0.1)
        np.testing.assert_array_equal(mask, 1.0)
    area = shapely.area(
        reproject_many(degrees.squares(), src_crs="EPSG:4326", dst_crs=UTM)
    )
    assert 0.4e6 < area.max() < 0.7e6


def test_the_same_code_takes_any_population_layer() -> None:
    cells = _in_degrees(_boxes(WEST, SOUTH, 500.0, 2, 2))
    grids = {"cells": _one(WEST + 500, SOUTH + 500)}
    one_layer = np.array([10.0, 20.0, 30.0, 40.0])
    other_layer = np.array([1.0, 0.0, 5.0, 2.0])
    first = population.density_on(one_layer, cells, grids, UTM)["cells"][0]
    second = population.density_on(other_layer, cells, grids, UTM)["cells"][0]
    assert first[0, 0] == pytest.approx(100.0)
    assert second[0, 0] == pytest.approx(8.0)
    # no population product is named: which layer the project uses is not its business
    source = inspect.getsource(population).lower()
    products = ("worldpop", "ghs_pop", "ghs-pop", "ghspop", "ghsl", "dataset_id")
    assert not [name for name in products if name in source]


def _age_bands(per_pixel: tuple[float, ...]) -> tuple[np.ndarray, dict[str, Any]]:
    """Four age groups on 40 x 40 pixels of 0.001 degrees over the test area."""
    lon, lat = reproject_coordinates(
        np.array([WEST]), np.array([SOUTH + 4000.0]), src_crs=UTM, dst_crs="EPSG:4326"
    )
    bands = np.stack([np.full((60, 100), value, np.float32) for value in per_pixel])
    profile = {
        "driver": "GTiff",
        "width": 100,
        "height": 60,
        "count": 4,
        "dtype": "float32",
        "crs": "EPSG:4326",
        "transform": from_origin(lon[0] - 0.01, lat[0] + 0.01, 0.001, 0.001),
    }
    return bands, profile


def test_the_age_figures_on_squares_are_the_default_methods_rule() -> None:
    """Under 5, 5 to 14, 15 to 64, 65 and over as 1, 2, 6 and 1: two in ten are
    vulnerable, and there are three children for six people of working age."""
    bands, profile = _age_bands((1, 2, 6, 1))
    grids = {"cells": _one(WEST + 1500, SOUTH + 1500)}
    vulnerable, dependency = population.age_on(bands, profile, grids)
    assert vulnerable["cells"][0][0, 0] == pytest.approx(20.0)
    assert dependency["cells"][0][0, 0] == pytest.approx(50.0)
    assert vulnerable["cells"][1][0, 0] == dependency["cells"][1][0, 0] == 1.0
    square = reproject_many(
        grids["cells"].squares().ravel(), src_crs=UTM, dst_crs="EPSG:4326"
    )
    share, ratio = population.age_figures(bands, profile, list(square), "EPSG:4326")
    assert (share[0], ratio[0]) == (pytest.approx(20.0), pytest.approx(50.0))


def test_a_square_where_nobody_lives_has_no_age_figure() -> None:
    bands, profile = _age_bands((0, 0, 0, 0))
    vulnerable, dependency = population.age_on(
        bands, profile, {"cells": _one(WEST + 1500, SOUTH + 1500)}
    )
    for value, mask in (vulnerable["cells"], dependency["cells"]):
        assert np.isnan(value[0, 0])
        assert mask[0, 0] == 0.0


def test_people_past_every_square_are_in_none() -> None:
    """A cell reaching past the squares gives them only its share inside: 40 of its
    100 people, not all of them."""
    cell = shapely.box(600.0, 0.0, 1600.0, 1000.0)
    squares = _boxes(0.0, 0.0, 1000.0, 1, 1)
    people, covered = population.people_in(np.array([100.0]), [cell], squares)
    np.testing.assert_allclose(people, [40.0])
    np.testing.assert_allclose(covered, [400_000.0])
