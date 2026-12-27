from __future__ import annotations

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from ghsci.imagery.zonal import band_means, zonal

CRS = "EPSG:32633"
DATA = np.array([[1, 1, 2, 2], [1, 1, 2, 2], [3, 3, 3, 3], [3, 3, 3, 3]], np.uint8)


def _write(path, data, dtype):
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=4,
        height=4,
        count=1,
        dtype=dtype,
        crs=CRS,
        transform=from_origin(0, 400, 100, 100),
    ) as dst:
        dst.write(data.astype(dtype), 1)
    return path


@pytest.fixture
def raster(tmp_path):
    return _write(tmp_path / "r.tif", DATA, "uint8")


@pytest.fixture
def weights(tmp_path):
    return _write(tmp_path / "w.tif", np.where(DATA == 3, 2.0, 1.0), "float32")


def test_mode_and_frac_measure_exact_coverage(raster):
    f = zonal(
        raster, [box(0, 130, 400, 270)], ["mode", "unique", "frac"], geometry_crs=CRS
    )
    assert f["mode"][0] == 3
    assert dict(zip(f["unique"][0], f["frac"][0], strict=True)) == pytest.approx(
        {3: 0.5, 1: 0.25, 2: 0.25}
    )


def test_sum_conserves_over_a_partition(raster):
    parts = [box(0, 0, 150, 400), box(150, 0, 400, 400)]
    whole = zonal(raster, [box(0, 0, 400, 400)], ["sum"], geometry_crs=CRS)["sum"][0]
    assert zonal(raster, parts, ["sum"], geometry_crs=CRS)[
        "sum"
    ].sum() == pytest.approx(whole)
    assert whole == DATA.sum()


def test_weighted_mean_uses_coverage_times_weight(raster, weights):
    f = zonal(
        raster,
        [box(0, 0, 400, 400)],
        ["weighted_mean"],
        weights=weights,
        geometry_crs=CRS,
    )
    w = np.where(DATA == 3, 2.0, 1.0)
    assert f["weighted_mean"][0] == pytest.approx((DATA * w).sum() / w.sum())


def test_geometries_keep_their_input_order(raster):
    boxes = [box(300, 0, 400, 100), box(0, 300, 100, 400)]
    assert list(zonal(raster, boxes, ["mean"], geometry_crs=CRS)["mean"]) == [3, 1]


def test_band_means_unchanged():
    from pyproj import Transformer

    to_4326 = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True)
    bands = np.stack(
        [np.arange(1.0, 17.0).reshape(4, 4), np.arange(10.0, 170.0, 10).reshape(4, 4)]
    )
    bands[:, 3, 3] = np.nan
    profile = {
        "driver": "GTiff",
        "width": 4,
        "height": 4,
        "dtype": "float64",
        "crs": CRS,
        "transform": from_origin(500000, 5000000, 100, 100),
    }

    def around(row, col):  # a 2 m box inside one pixel, given in EPSG:4326
        x, y = 500000 + 100 * (col + 0.5), 5000000 - 100 * (row + 0.5)
        return box(*to_4326.transform(x - 1, y - 1), *to_4326.transform(x + 1, y + 1))

    out = band_means(bands, profile, [around(1, 2), around(3, 3)])
    assert out.shape == (2, 2)
    assert out[0] == pytest.approx([7.0, 70.0])
    assert np.isnan(out[1]).all()


@pytest.mark.parametrize("op", ["mean", "mode"])
def test_heat_cells_match_feature_order_across_batches(monkeypatch, op):
    import exactextract

    from ghsci.imagery import zonal as module
    from ghsci.imagery.grid import Grid
    from ghsci.spatial.geo import reproject

    grid = Grid(CRS, 500000, 5000000, 100, 4, 4)
    # Unequal overlaps, a tie, an outside cell, a sub-centimetre sliver and
    # a repeated cell. Preserve the order even when a batch ends in no data.
    cells = [
        reproject(
            box(500000 + x, 4999900, 500000 + right, 5000000),
            src_crs=CRS,
            dst_crs="EPSG:4326",
        )
        for x, right in [(90, 230), (500, 600), (100, 300), (0, 100.001), (90, 230)]
    ]
    bands = np.stack([DATA, DATA + 10]).astype(float)
    bands[1, 0, 0] = np.nan
    expected = band_means(
        bands,
        grid.profile(2, "float32", np.nan),
        cells,
        op=f"{op}(min_coverage_frac=0.0001)",
    )
    extract = exactextract.exact_extract
    calls = []

    def record(source, frame, *args, **kwargs):
        calls.append((len(frame), kwargs.get("strategy")))
        return extract(source, frame, *args, **kwargs)

    monkeypatch.setattr(exactextract, "exact_extract", record)
    monkeypatch.setattr(module, "_HEAT_BATCH_SIZE", 2)
    result = module.squares_to_cells(bands, grid, cells, op=op)
    np.testing.assert_array_equal(result, expected)
    assert np.isnan(result[1]).all()
    assert np.isnan(result[3, 1])
    assert calls == [(n, "raster-sequential") for n in (2, 2, 1)]
    assert module.squares_to_cells(bands, grid, [], op=op).shape == (0, 2)
