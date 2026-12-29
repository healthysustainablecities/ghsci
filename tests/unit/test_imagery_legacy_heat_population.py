"""Legacy's population inputs at its grids, from any population layer
(``ghsci.imagery.legacy_heat_inputs.ages`` and ``density``)."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
import shapely
from rasterio.transform import from_origin

from ghsci.imagery import legacy_heat_inputs as inputs
from ghsci.imagery.ee_emulation import Layer, Points
from ghsci.roi._geometry import geodesic_area_km2
from ghsci.spatial.geo import reproject_coordinates

pytestmark = pytest.mark.unit

UTM = "EPSG:32635"
#: Near Tallinn, where a square of the lattice in degrees is about half as wide as tall.
WEST, SOUTH = 370_000.0, 6_586_000.0


def _one(x: float, y: float) -> Points:
    """One 1 km square centred on ``(x, y)``."""
    return Points(np.array([[x]]), np.array([[y]]), UTM, 1000.0)


def test_no_population_product_is_named() -> None:
    """Which layer the project uses is not this module's business."""
    source = (
        inspect.getsource(inputs.ages) + inspect.getsource(inputs.density)
    ).lower()
    products = ("worldpop", "ghs_pop", "ghs-pop", "ghspop", "ghsl", "dataset_id")
    assert not [name for name in products if name in source]


def _age_bands(per_pixel: tuple[float, ...]) -> tuple[np.ndarray, dict[str, Any]]:
    """Bands of one value each on 60 x 100 pixels of 0.001 degrees over the test area:
    the four age groups, then (for the legacy recipe) the total population."""
    lon, lat = reproject_coordinates(
        np.array([WEST]), np.array([SOUTH + 4000.0]), src_crs=UTM, dst_crs="EPSG:4326"
    )
    bands = np.stack([np.full((60, 100), value, np.float32) for value in per_pixel])
    profile = {
        "driver": "GTiff",
        "width": 100,
        "height": 60,
        "count": len(per_pixel),
        "dtype": "float32",
        "crs": "EPSG:4326",
        "transform": from_origin(lon[0] - 0.01, lat[0] + 0.01, 0.001, 0.001),
    }
    return bands, profile


def _legacy(per_pixel: tuple[float, ...]) -> tuple[Layer, Layer]:
    bands, profile = _age_bands(per_pixel)
    vulnerable, dependency = inputs.ages(
        bands, profile, {"cells": _one(WEST + 1500, SOUTH + 1500)}
    )
    return vulnerable["cells"], dependency["cells"]


def test_vulnerable_share_divides_by_the_total_band() -> None:
    """Legacy divides by the product's own total (``legacy:1545``), not the sum of the
    age bands: 2 vulnerable of 20 people is 10 %, though the bands sum to 10."""
    (share, mask), _ = _legacy((1, 2, 6, 1, 20))
    assert share[0, 0] == pytest.approx(10.0)
    assert mask[0, 0] == 1.0


def test_child_dependency_is_children_over_working_ages() -> None:
    """(children / total) / (working / total) x 100 (``legacy:1564-1650``)."""
    _, (ratio, mask) = _legacy((1, 2, 6, 1, 20))
    assert ratio[0, 0] == pytest.approx(50.0)
    assert mask[0, 0] == 1.0


def test_no_total_no_rate() -> None:
    for figure, mask in _legacy((1, 2, 6, 1, 0)):
        assert np.isnan(figure[0, 0])
        assert mask[0, 0] == 0.0


def test_a_zero_rate_is_masked() -> None:
    """Legacy masks a rate of exactly 0 (``legacy:1553-1557``, ``1646-1650``)."""
    for figure, mask in _legacy((0, 0, 6, 0, 6)):
        assert np.isnan(figure[0, 0])
        assert mask[0, 0] == 0.0


def test_ages_are_read_on_their_products_pyramid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A clip of the national age files reads as Earth Engine reads the country's
    image: the product's size caps the level and its corner places the blocks."""
    seen: list[tuple[int, Any]] = []
    real = inputs.raster_at

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append((args[3], kwargs.get("origin")))
        return real(*args, **kwargs)

    monkeypatch.setattr(inputs, "raster_at", spy)
    bands, profile = _age_bands((1, 2, 6, 1, 20))
    profile |= {"product_size": 43_200, "product_origin": (20.0, 60.5)}
    inputs.ages(bands, profile, {"cells": _one(WEST + 1500, SOUTH + 1500)})
    assert set(seen) == {(43_200, (20.0, 60.5))}


def _raster(
    tmp_path: Path,
    value: float | tuple[float, ...],
    crs: str,
    transform: Any,
    nodata: float = -1.0,
) -> Path:
    """A 40 x 40 raster of ``value`` per pixel, one band per value."""
    values = value if isinstance(value, tuple) else (value,)
    path = tmp_path / "people.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=40,
        height=40,
        count=len(values),
        dtype="float32",
        crs=crs,
        transform=transform,
        nodata=nodata,
    ) as dst:
        for band, one in enumerate(values, start=1):
            dst.write(np.full((40, 40), one, np.float32), band)
    return path


def _people(tmp_path: Path, values: np.ndarray, pixel: float, **profile: Any) -> Path:
    """``values`` people per pixel of ``pixel`` metres, north-west corner at
    ``(WEST, SOUTH + 4000)``."""
    path = tmp_path / f"people_{pixel:g}.tif"
    options = {
        "driver": "GTiff",
        "height": values.shape[0],
        "width": values.shape[1],
        "count": 1,
        "dtype": "float64",
        "crs": UTM,
        "transform": from_origin(WEST, SOUTH + 4000, pixel, pixel),
        "nodata": -1.0,
    }
    with rasterio.open(path, "w", **options | profile) as dst:
        dst.write(values, 1)
    return path


def _density(path: Path, points: Points, **options: Any) -> Layer:
    given = {"nodata_is_nobody": True} | options
    return inputs.density(path, {"cells": points}, **given)["cells"]


def test_density_per_km2_in_degrees_and_metres(tmp_path: Path) -> None:
    """A raster of people per pixel becomes people per km² in any CRS."""
    centre = _one(WEST + 500, SOUTH + 500)
    metric = _raster(
        tmp_path, 7.0, UTM, from_origin(WEST - 1000, SOUTH + 3000, 100, 100)
    )
    value, mask = _density(metric, centre)
    assert value[0, 0] == pytest.approx(700.0, rel=2e-3)
    assert mask[0, 0] == pytest.approx(1.0)

    (lon,), (lat,) = reproject_coordinates(
        np.array([WEST + 500]),
        np.array([SOUTH + 500]),
        src_crs=UTM,
        dst_crs="EPSG:4326",
    )
    step = 0.001
    degrees = _raster(
        tmp_path, 3.0, "EPSG:4326", from_origin(lon - 0.02, lat + 0.02, step, step)
    )
    value, _ = _density(degrees, centre)
    pixel = shapely.box(lon - step / 2, lat - step / 2, lon + step / 2, lat + step / 2)
    assert value[0, 0] == pytest.approx(3.0 / geodesic_area_km2(pixel), rel=2e-3)


def test_density_does_not_depend_on_the_rasters_resolution(tmp_path: Path) -> None:
    """The same people at 100 m and summed to 1 km give one density in every square.
    One crowded pixel at a square's centre is not that square's density."""
    fine = np.random.default_rng(1).gamma(0.3, 60.0, (40, 40))
    fine[5, 5] = 900.0
    coarse = fine.reshape(4, 10, 4, 10).sum(axis=(1, 3))
    x, y = np.meshgrid(
        WEST + 500 + 1000 * np.arange(4), SOUTH + 3500 - 1000 * np.arange(4)
    )
    squares = Points(x, y, UTM, 1000.0)
    from_fine, _ = _density(_people(tmp_path, fine, 100.0), squares)
    from_coarse, _ = _density(_people(tmp_path, coarse, 1000.0), squares)
    np.testing.assert_allclose(from_fine, from_coarse, rtol=1e-9)
    np.testing.assert_allclose(from_fine, coarse, rtol=2e-3)


def test_density_reads_the_grids_band(tmp_path: Path) -> None:
    """The grid's configured band, not always the first."""
    path = _raster(
        tmp_path, (1.0, 7.0), UTM, from_origin(WEST - 1000, SOUTH + 3000, 100, 100)
    )
    centre = _one(WEST + 500, SOUTH + 500)
    assert _density(path, centre, band=2)[0][0, 0] == pytest.approx(700.0, rel=2e-3)
    assert _density(path, centre)[0][0, 0] == pytest.approx(100.0, rel=2e-3)


def test_density_takes_the_products_meaning_of_nodata(tmp_path: Path) -> None:
    """Half a square without data: nobody there, or left out of people and area."""
    values = np.full((40, 40), 5.0)
    values[:, :5] = -1.0
    path, square = _people(tmp_path, values, 100.0), _one(WEST + 500, SOUTH + 3500)
    value, mask = _density(path, square)
    assert value[0, 0] == pytest.approx(250.0, rel=2e-3)
    assert mask[0, 0] == pytest.approx(1.0)
    value, mask = _density(path, square, nodata_is_nobody=False)
    assert value[0, 0] == pytest.approx(500.0, rel=2e-3)
    assert mask[0, 0] == pytest.approx(0.5)


def test_density_past_the_rasters_edge_is_unknown(tmp_path: Path) -> None:
    """Outside the file nothing is known, whatever NoData means inside it."""
    path = _people(tmp_path, np.full((40, 40), 5.0), 100.0)
    value, mask = _density(path, _one(WEST, SOUTH + 3500))
    assert value[0, 0] == pytest.approx(500.0, rel=2e-3)
    assert mask[0, 0] == pytest.approx(0.5)
    value, mask = _density(path, _one(WEST - 50_000, SOUTH + 3500))
    assert np.isnan(value[0, 0])
    assert mask[0, 0] == 0.0
