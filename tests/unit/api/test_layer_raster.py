"""One band of a layer's file, as the map draws it."""

from __future__ import annotations

import base64
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform

from ghsci.api import layer_raster as lr

pytestmark = pytest.mark.unit


def _layer(path: Path, bands: np.ndarray, *, res: float = 40.0) -> Path:
    count, height, width = bands.shape
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=count,
        dtype="float32",
        crs="EPSG:32633",
        transform=from_origin(500_000.0, 5_500_000.0, res, res),
        nodata=np.nan,
    ) as dst:
        dst.write(bands.astype("float32"))
    return path


def _values(raster: lr.LayerRaster) -> np.ndarray:
    return np.frombuffer(base64.b64decode(raster.values), dtype="<i2").reshape(
        raster.height, raster.width
    )


def test_a_band_keeps_its_values_its_gaps_and_its_place(tmp_path: Path) -> None:
    ndvi = np.full((30, 40), 0.25, dtype="float32")
    ndvi[:15] = 0.6123
    ndvi[20:, 30:] = np.nan
    counts = np.full((30, 40), 7.0, dtype="float32")
    path = _layer(tmp_path / "ndvi.tif", np.stack([ndvi, counts]))

    raster = lr.layer_raster(path, 1, scale=10_000, unit="ndvi")
    values = _values(raster)

    assert (raster.scale, raster.nodata, raster.unit) == (10_000, -32768, "ndvi")
    # the same ground, to within the warp's own pixel
    assert abs(raster.width - 40) <= 2 and abs(raster.height - 30) <= 2
    assert set(np.unique(values)) == {-32768, 2500, 6123}
    # the north is first, and the gap is in the south-east
    assert values[2, 2] == 6123 and values[-3, 2] == 2500
    assert values[-3, -3] == -32768
    # the corners are the file's own
    xs, ys = transform(
        "EPSG:32633", "EPSG:4326", [500_000.0, 501_600.0], [5_500_000.0, 5_498_800.0]
    )
    west, south, east, north = raster.bounds
    assert west == pytest.approx(min(xs), abs=1e-3)
    assert east == pytest.approx(max(xs), abs=1e-3)
    assert north == pytest.approx(max(ys), abs=1e-3)
    assert south == pytest.approx(min(ys), abs=1e-3)
    # the other band is the other band
    assert set(np.unique(_values(lr.layer_raster(path, 2, scale=1, unit="index")))) >= {
        7
    }


def test_a_value_past_sixteen_bits_is_held_at_the_edge_not_wrapped(
    tmp_path: Path,
) -> None:
    path = _layer(tmp_path / "hot.tif", np.full((1, 4, 4), 400.0))
    values = _values(lr.layer_raster(path, 1, scale=100, unit="celsius"))
    assert values.max() == 32767 and values[values != -32768].min() == 32767


def test_a_layer_too_large_is_read_coarser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _layer(tmp_path / "big.tif", np.full((1, 60, 80), 0.5))
    whole = lr.layer_raster(path, 1, scale=10_000, unit="ndvi")
    monkeypatch.setattr(lr, "MAX_PIXELS", 1_200)
    coarse = lr.layer_raster(path, 1, scale=10_000, unit="ndvi")
    assert coarse.width * coarse.height <= 1_300 < whole.width * whole.height
    # the same ground
    assert coarse.bounds == whole.bounds
    assert 5000 in _values(coarse)
