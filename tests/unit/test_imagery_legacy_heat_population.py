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


def test_density_per_km2_in_degrees_and_metres(tmp_path: Path) -> None:
    """Legacy reads a people-per-km² raster at the cell (``legacy:1491``); a raster of
    people per pixel gives the same once each pixel is divided by its area."""
    centre = _one(WEST + 500, SOUTH + 500)
    metric = _raster(
        tmp_path, 7.0, UTM, from_origin(WEST - 1000, SOUTH + 3000, 100, 100)
    )
    value, mask = inputs.density(metric, {"cells": centre})["cells"]
    assert value[0, 0] == pytest.approx(700.0)
    assert mask[0, 0] == 1.0

    (lon,), (lat,) = reproject_coordinates(
        np.array([WEST + 500]),
        np.array([SOUTH + 500]),
        src_crs=UTM,
        dst_crs="EPSG:4326",
    )
    step = 0.0005
    degrees = _raster(
        tmp_path, 3.0, "EPSG:4326", from_origin(lon - 0.01, lat + 0.01, step, step)
    )
    value, _ = inputs.density(degrees, {"cells": centre})["cells"]
    pixel = shapely.box(lon - step / 2, lat - step / 2, lon + step / 2, lat + step / 2)
    assert value[0, 0] == pytest.approx(3.0 / geodesic_area_km2(pixel), rel=1e-3)


def test_density_reads_the_grids_band(tmp_path: Path) -> None:
    """The grid's configured band, not always the first."""
    path = _raster(
        tmp_path, (1.0, 7.0), UTM, from_origin(WEST - 1000, SOUTH + 3000, 100, 100)
    )
    centre = {"cells": _one(WEST + 500, SOUTH + 500)}
    assert inputs.density(path, centre, band=2)["cells"][0][0, 0] == pytest.approx(
        700.0
    )
    assert inputs.density(path, centre)["cells"][0][0, 0] == pytest.approx(100.0)


def test_density_is_ranged_on_the_rasters_own_pixels_centred_in_the_region(
    tmp_path: Path,
) -> None:
    """``legacy:1892``: ``reduceRegion(minMax, scale)`` on one image reads it in its
    own projection, so the range is over the raster's pixels whose centres are in
    the region, not over legacy's lattice."""
    path = tmp_path / "people.tif"
    values = np.arange(16, dtype=np.float32).reshape(4, 4) * 10.0
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=4,
        height=4,
        count=1,
        dtype="float32",
        crs=UTM,
        transform=from_origin(WEST, SOUTH + 4000, 1000, 1000),
        nodata=-1.0,
    ) as dst:
        dst.write(values, 1)
    # pixel (row 1, col 1) is 50, its centre in; (row 2, col 2) is 100, centre in;
    # the region reaches into (row 3, col 3) = 150 but not to its centre
    region = shapely.box(WEST + 1200, SOUTH + 600, WEST + 3400, SOUTH + 2800)
    assert inputs.density_range(path, region, UTM) == pytest.approx((50.0, 100.0))
