"""A lattice raster becomes 24-bit value tiles: integer codes in an RGB PNG, binned
by the block rule below ``exact_zoom`` and warped nearest from it (ADR 0027)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import rasterio
from pyproj import Proj, Transformer
from rasterio.enums import Resampling
from rasterio.transform import Affine, from_bounds
from rasterio.warp import reproject

from ghsci.spatial.geo import MERCATOR_HALF
from ghsci.spatial.lattice import Lattice
from ghsci.spatial.value_raster import (
    RasterFiles,
    Rule,
    _nearest,
    encode_codes,
    raster_facts,
    render_tile,
)
from tests._support.value_tiles import cell_pixel, decode_tile

pytestmark = pytest.mark.unit

MOLLWEIDE = "ESRI:54009"
TOP_CODE = 2**24 - 1


def _write(
    path: Path,
    bands: np.ndarray,
    transform: Affine,
    *,
    rule: Rule = "nearest",
    people: np.ndarray | None = None,
    scope: np.ndarray | None = None,
) -> RasterFiles:
    """A layer as the map finds it: its values, and the other files its rule reads."""

    def tif(name: str, data: np.ndarray) -> Path:
        to = path.with_suffix(name)
        count, height, width = data.shape
        with rasterio.open(
            to,
            "w",
            driver="GTiff",
            width=width,
            height=height,
            count=count,
            dtype=data.dtype,
            crs=MOLLWEIDE,
            transform=transform,
        ) as dst:
            dst.write(data)
        return to

    return RasterFiles(
        tif(".tif", bands),
        rule=rule,
        people=None if people is None else tif(".people.tif", people[None]),
        scope=None
        if scope is None
        else tif(".scope.tif", scope[None].astype(np.uint8)),
    )


def _origin(lon: float, lat: float) -> tuple[float, float]:
    """A Mollweide point on the 100 m lattice near ``(lon, lat)``."""
    x, y = Transformer.from_crs("EPSG:4326", MOLLWEIDE, always_xy=True).transform(
        lon, lat
    )
    return round(x, -2), round(y, -2)


def _lattice(lon: float = 10.0, lat: float = 42.0) -> Affine:
    x0, y0 = _origin(lon, lat)
    return Affine(100.0, 0.0, x0, 0.0, -100.0, y0)


def _tile_of(transform: Affine, row: int, col: int, z: int) -> tuple[int, int]:
    return cell_pixel(Lattice.of(MOLLWEIDE, transform[:6]), row, col, z)[0]


def _mercator_centres(
    transform: Affine, rows: np.ndarray, cols: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    xs = transform.c + (cols + 0.5) * transform.a
    ys = transform.f + (rows + 0.5) * transform.e
    to_mercator = Transformer.from_crs(MOLLWEIDE, "EPSG:3857", always_xy=True)
    return to_mercator.transform(xs, ys)  # type: ignore[no-any-return]


def _brute_force_pixels(
    transform: Affine, shape: tuple[int, int], z: int, x: int, y: int
) -> np.ndarray:
    """The tile pixel (flat index, or -1 outside) each cell's centre falls in."""
    rows, cols = np.indices(shape)
    mx, my = _mercator_centres(transform, rows.ravel(), cols.ravel())
    res = 2 * MERCATOR_HALF / (256 * 2**z)
    px = np.floor((mx - (-MERCATOR_HALF + x * 256 * res)) / res).astype(int)
    py = np.floor(((MERCATOR_HALF - y * 256 * res) - my) / res).astype(int)
    inside = (px >= 0) & (px < 256) & (py >= 0) & (py < 256)
    return np.where(inside, py * 256 + px, -1)


def test_codes_round_trip_within_half_a_step(tmp_path: Path) -> None:
    values = np.linspace(-3.7, 1234.5, 400, dtype=np.float32).reshape(1, 20, 20)
    facts = raster_facts(_write(tmp_path / "v.tif", values, _lattice(), rule="mean"))
    assert facts is not None
    rgb = encode_codes(values[0], facts)
    assert rgb.shape == (3, 20, 20) and rgb.dtype == np.uint8
    codes = (rgb[0].astype(np.int64) << 16) | (rgb[1].astype(np.int64) << 8) | rgb[2]
    decoded = facts.vmin + (codes - 1) * facts.step
    assert np.abs(decoded - values[0]).max() <= facts.step / 2 + 1e-9
    assert codes.ravel()[0] == 1 and codes.ravel()[-1] == TOP_CODE


@pytest.mark.parametrize(
    ("top", "value", "code"),
    [
        (4.0, 3.0, 12582912),
        (4.0, 1.0, 4194305),
        (10.0, 0.1, 167773),
        # of the float64 itself the code is 13472104
        (1.0, 0.803, 13472103),
    ],
)
def test_a_value_has_the_code_the_map_gives_it_as_a_break(
    tmp_path: Path, top: float, value: float, code: int
) -> None:
    """The same cases as ``valueRaster.test.ts``: a half goes up, and the code is that
    of the value's float32. A cell coded below its own value's break is painted one
    class too low."""
    values = np.array([[[0.0, value], [top, top]]], dtype=np.float64)
    facts = raster_facts(_write(tmp_path / "b.tif", values, _lattice(), rule="mean"))
    assert facts is not None
    r, g, b = encode_codes(values[0], facts)[:, 0, 1].astype(int)
    assert (r << 16 | g << 8 | b) == code


def test_constant_layer_uses_step_one(tmp_path: Path) -> None:
    values = np.full((1, 4, 4), 5.0, dtype=np.float32)
    facts = raster_facts(_write(tmp_path / "c.tif", values, _lattice(), rule="peak"))
    assert facts is not None and facts.step == 1.0 and facts.vmin == 5.0
    rgb = encode_codes(values[0], facts)
    assert (rgb[0] == 0).all() and (rgb[1] == 0).all() and (rgb[2] == 1).all()


def test_nan_is_code_zero(tmp_path: Path) -> None:
    values = np.array([[[np.nan, 1.0], [2.0, np.nan]]], dtype=np.float32)
    facts = raster_facts(_write(tmp_path / "n.tif", values, _lattice(), rule="mean"))
    assert facts is not None
    rgb = encode_codes(values[0], facts)
    assert (rgb[:, 0, 0] == 0).all() and (rgb[:, 1, 1] == 0).all()
    assert rgb[:, 0, 1].any()


def test_no_finite_value_has_no_facts(tmp_path: Path) -> None:
    values = np.full((1, 3, 3), np.nan, dtype=np.float32)
    assert (
        raster_facts(_write(tmp_path / "e.tif", values, _lattice(), rule="mean"))
        is None
    )


def test_peak_block_keeps_a_lone_count(tmp_path: Path) -> None:
    values = np.zeros((1, 200, 200), dtype=np.float32)
    values[0, 101, 57] = 3.0
    transform = _lattice()
    files = _write(tmp_path / "p.tif", values, transform, rule="peak")
    facts = raster_facts(files)
    assert facts is not None and facts.exact_zoom > 8
    x, y = _tile_of(transform, 101, 57, 8)
    png = render_tile(files, facts, 8, x, y)
    assert png is not None
    assert np.nanmax(decode_tile(png, facts)) == pytest.approx(3.0, abs=facts.step)


def _block_case(
    tmp_path: Path,
    bands: np.ndarray,
    rule: Rule,
    people: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray, float]:
    """``(decoded tile, pixel of each cell, step)`` of a z8 tile."""
    transform = _lattice()
    files = _write(tmp_path / "b.tif", bands, transform, rule=rule, people=people)
    facts = raster_facts(files)
    assert facts is not None and facts.exact_zoom > 8
    x, y = _tile_of(transform, 100, 100, 8)
    png = render_tile(files, facts, 8, x, y)
    assert png is not None
    pixels = _brute_force_pixels(transform, bands.shape[1:], 8, x, y)
    return decode_tile(png, facts).ravel(), pixels, facts.step


def test_mean_block_is_sum_over_count_of_cell_centres(tmp_path: Path) -> None:
    rng = np.random.default_rng(1)
    values = rng.uniform(0, 50, (1, 200, 200)).astype(np.float32)
    values[0, :, :30] = np.nan
    decoded, pixels, step = _block_case(tmp_path, values, "mean")
    flat = values[0].ravel().astype(np.float64)
    for pixel in np.unique(pixels[(pixels >= 0) & np.isfinite(flat)]):
        expected = flat[(pixels == pixel) & np.isfinite(flat)].mean()
        assert decoded[pixel] == pytest.approx(expected, abs=step / 2 + 1e-5)
    assert np.isnan(decoded[np.setdiff1d(np.arange(65536), pixels)]).all()


def test_weighted_block_is_sum_vw_over_sum_w(tmp_path: Path) -> None:
    rng = np.random.default_rng(2)
    value = rng.uniform(0, 1, (200, 200))
    weight = rng.uniform(0, 100, (200, 200))
    decoded, pixels, step = _block_case(tmp_path, value[None], "weighted", weight)
    v, w = value.ravel(), weight.ravel()
    for pixel in np.unique(pixels[pixels >= 0]):
        held = pixels == pixel
        expected = (v[held] * w[held]).sum() / w[held].sum()
        assert decoded[pixel] == pytest.approx(expected, abs=step / 2 + 1e-5)


def test_a_square_without_people_weighs_nothing(tmp_path: Path) -> None:
    """A value where the population is missing weighs 0: its block has the mean of
    the others, not a hole."""
    rng = np.random.default_rng(8)
    value = rng.uniform(0, 1, (200, 200))
    people = np.full((200, 200), 10.0)
    people[::2] = np.nan
    decoded, pixels, step = _block_case(tmp_path, value[None], "weighted", people)
    v, peopled = value.ravel(), np.isfinite(people.ravel())
    mixed = 0
    for pixel in np.unique(pixels[pixels >= 0]):
        held = pixels == pixel
        mixed += peopled[held].any() and not peopled[held].all()
        used = held & peopled if peopled[held].any() else held
        assert decoded[pixel] == pytest.approx(v[used].mean(), abs=step / 2 + 1e-5)
    assert mixed


def test_weighted_block_with_no_population_falls_back_to_mean(
    tmp_path: Path,
) -> None:
    rng = np.random.default_rng(3)
    value = rng.uniform(0, 1, (200, 200))
    nobody = np.zeros((200, 200))
    decoded, pixels, step = _block_case(tmp_path, value[None], "weighted", nobody)
    v = value.ravel()
    for pixel in np.unique(pixels[pixels >= 0]):
        expected = v[pixels == pixel].mean()
        assert decoded[pixel] == pytest.approx(expected, abs=step / 2 + 1e-5)


@pytest.mark.parametrize(
    ("rule", "block"),
    [
        ("peak", 4.0),
        ("mean", (1 + 2 + 4) / 3),
        ("weighted", (1 * 10 + 4 * 30) / 40),
    ],
)
def test_a_tile_holds_the_squares_in_scope_that_have_a_value(
    tmp_path: Path, rule: Rule, block: float
) -> None:
    """Five squares: 1, 2 (nobody counted there) and 4 draw; one has no value, and
    one is out of scope. One block holds them all; from ``exact_zoom`` each is drawn
    as itself."""
    value = np.array([[1.0, 2.0, 4.0, np.nan, 1000.0]])
    people = np.array([[10.0, np.nan, 30.0, 50.0, 70.0]])
    scope = np.array([[1, 1, 1, 1, 0]])
    transform = _lattice()
    files = _write(
        tmp_path / "v.tif",
        value[None],
        transform,
        rule=rule,
        people=people if rule == "weighted" else None,
        scope=scope,
    )
    facts = raster_facts(files)
    assert facts is not None
    assert (facts.vmin, facts.step) == (1.0, 3.0 / (TOP_CODE - 1))
    assert (facts.percentiles[0], facts.percentiles[-1]) == (1.0, 4.0)

    x, y = _tile_of(transform, 0, 0, 2)
    png = render_tile(files, facts, 2, x, y)
    assert png is not None
    decoded = decode_tile(png, facts)
    assert decoded[np.isfinite(decoded)] == pytest.approx([block], abs=facts.step)

    z = facts.exact_zoom
    seen: set[float] = set()
    for tile in {_tile_of(transform, 0, col, z) for col in range(5)}:
        png = render_tile(files, facts, z, *tile)
        if png is not None:
            decoded = decode_tile(png, facts)
            seen |= set(decoded[np.isfinite(decoded)].round(5).tolist())
    assert seen == {1.0, 2.0, 4.0}


def test_nearest_from_exact_zoom_never_mixes_cells(tmp_path: Path) -> None:
    """The switch is at ``exact_zoom`` itself: the zoom below bins (means of whole
    numbers), ``exact_zoom`` picks cells' own values, and every pixel whose centre
    is on the lattice has one (no gap where a pixel caught no cell centre)."""
    rng = np.random.default_rng(4)
    values = rng.integers(0, 10, (1, 200, 200)).astype(np.float32)
    transform = _lattice()
    files = _write(tmp_path / "i.tif", values, transform, rule="mean")
    facts = raster_facts(files)
    assert facts is not None
    z = facts.exact_zoom
    x, y = _tile_of(transform, 100, 100, z)
    png = render_tile(files, facts, z, x, y)
    assert png is not None
    decoded = decode_tile(png, facts)
    painted = decoded[np.isfinite(decoded)]
    assert painted.size > 0
    assert np.abs(painted - np.round(painted)).max() <= facts.step
    # every pixel centred on the lattice is painted
    res = 2 * MERCATOR_HALF / (256 * 2**z)
    py, px = np.indices((256, 256))
    mx = -MERCATOR_HALF + x * 256 * res + (px.ravel() + 0.5) * res
    my = MERCATOR_HALF - y * 256 * res - (py.ravel() + 0.5) * res
    to_lattice = Transformer.from_crs("EPSG:3857", MOLLWEIDE, always_xy=True)
    lx, ly = to_lattice.transform(mx, my)
    col, row = ~transform * (lx, ly)
    on_lattice = (col >= 0) & (col < 200) & (row >= 0) & (row < 200)
    assert on_lattice.any()
    assert np.isfinite(decoded.ravel()[on_lattice]).all()
    # one zoom out the block rule mixes cells
    bx, by = _tile_of(transform, 100, 100, z - 1)
    binned = render_tile(files, facts, z - 1, bx, by)
    assert binned is not None
    means = decode_tile(binned, facts)
    means = means[np.isfinite(means)]
    assert np.abs(means - np.round(means)).max() > facts.step


def test_nearest_equals_gdal_nearest_warp(tmp_path: Path) -> None:
    """The numpy lookup picks the same cell as GDAL's ``nearest`` warp, kept here
    as the reference only."""
    rng = np.random.default_rng(6)
    values = rng.uniform(0, 50, (1, 300, 300)).astype(np.float32)
    values[0, :40, :] = np.nan
    transform = _lattice()
    files = _write(tmp_path / "n.tif", values, transform, rule="mean")
    facts = raster_facts(files)
    assert facts is not None
    compared = 0
    with rasterio.open(files.value) as src:
        for z in (facts.exact_zoom, facts.exact_zoom + 1, facts.exact_zoom + 2):
            for row, col in [(0, 0), (40, 150), (150, 150), (299, 299)]:
                x, y = _tile_of(transform, row, col, z)
                size = 2 * MERCATOR_HALF / 2**z
                minx, maxy = -MERCATOR_HALF + x * size, MERCATOR_HALF - y * size
                ours = _nearest(src, files, minx, maxy, size / 256)
                gdal = np.full((256, 256), np.nan)
                reproject(
                    source=rasterio.band(src, 1),
                    destination=gdal,
                    src_nodata=np.nan,
                    dst_transform=from_bounds(
                        minx, maxy - size, minx + size, maxy, 256, 256
                    ),
                    dst_crs="EPSG:3857",
                    dst_nodata=np.nan,
                    resampling=Resampling.nearest,
                )
                np.testing.assert_array_equal(ours, gdal)
                compared += int(np.isfinite(gdal).sum())
    assert compared > 0


def test_block_rule_has_no_raster_edge_error(tmp_path: Path) -> None:
    rng = np.random.default_rng(5)
    values = rng.uniform(0, 50, (1, 200, 200)).astype(np.float32)
    transform = _lattice()
    padded = np.full((1, 260, 260), np.nan, dtype=np.float32)
    padded[0, 30:230, 30:230] = values[0]
    tight = _write(tmp_path / "tight.tif", values, transform, rule="mean")
    loose = _write(
        tmp_path / "loose.tif",
        padded,
        transform @ Affine.translation(-30, -30),
        rule="mean",
    )
    x, y = _tile_of(transform, 100, 100, 8)
    tiles = []
    for files in (tight, loose):
        facts = raster_facts(files)
        assert facts is not None
        png = render_tile(files, facts, 8, x, y)
        assert png is not None
        tiles.append(decode_tile(png, facts))
    np.testing.assert_array_equal(tiles[0], tiles[1])


def test_tile_outside_bounds_is_none(tmp_path: Path) -> None:
    values = np.ones((1, 10, 10), dtype=np.float32)
    files = _write(tmp_path / "o.tif", values, _lattice(), rule="mean")
    facts = raster_facts(files)
    assert facts is not None
    assert render_tile(files, facts, 8, 0, 0) is None
    assert render_tile(files, facts, facts.exact_zoom + 1, 0, 0) is None


def test_exact_zoom_uses_narrowest_mercator_width(tmp_path: Path) -> None:
    values = np.ones((1, 5, 5), dtype=np.float32)
    zooms = {}
    for lat in (0.0, 60.0):
        files = _write(
            tmp_path / f"{lat}.tif", values, _lattice(10.0, lat), rule="mean"
        )
        facts = raster_facts(files)
        assert facts is not None
        zooms[lat] = facts.exact_zoom
        assert facts.maxzoom == facts.exact_zoom + 2
    # Mercator stretches a cell by 1/cos(lat): twice as wide at 60°N, so one zoom
    # coarser; at the equator a 100 m Mollweide cell is about 90 m tall.
    world = 40075016.686
    assert world / (256 * 2 ** zooms[0.0]) < 90 < world / (256 * 2 ** (zooms[0.0] - 1))
    assert zooms[60.0] == zooms[0.0] - 1


def test_crs_is_a_proj_string(tmp_path: Path) -> None:
    values = np.ones((1, 2, 2), dtype=np.float32)
    facts = raster_facts(_write(tmp_path / "m.tif", values, _lattice(), rule="mean"))
    assert facts is not None
    assert facts.crs.startswith("+proj=moll ")
    assert facts.transform == list(_lattice())[:6]
    west, south, east, north = facts.bounds
    assert 9.9 < west < east < 10.2 and 41.9 < south < north < 42.1


def test_a_client_finds_the_cell_under_a_point_on_a_local_datum(
    tmp_path: Path,
) -> None:
    """The British grid has its own datum, which the PROJ string a client reads
    cannot carry: read alone it puts a London point about 125 m off, a cell away
    on a 100 m lattice. ``transform`` makes up for it, so a client that projects
    with ``crs`` and nothing else lands on the cell the tiles draw."""
    british, side = "EPSG:27700", 300
    lattice = Affine(100, 0, 515_000, 0, -100, 195_000)
    path = tmp_path / "london.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=side,
        height=side,
        count=1,
        dtype="float32",
        crs=british,
        transform=lattice,
    ) as dst:
        dst.write(np.ones((1, side, side), dtype=np.float32))
    facts = raster_facts(RasterFiles(path))
    assert facts is not None

    cols, rows = np.meshgrid(np.arange(0, side, 23), np.arange(0, side, 23))
    lon, lat = Transformer.from_crs(british, "EPSG:4326", always_xy=True).transform(
        *(lattice * (cols + 0.5, rows + 0.5))
    )
    # a client: the projection's arithmetic on the point, then the transform
    col, row = ~Affine(*facts.transform) * Proj(facts.crs)(lon, lat)
    assert np.abs(col - (cols + 0.5)).max() * 100 < 0.01
    assert np.abs(row - (rows + 0.5)).max() * 100 < 0.01


def test_untagged_float64_composite_is_nearest_at_every_zoom(tmp_path: Path) -> None:
    values = np.arange(40000, dtype=np.float64).reshape(1, 200, 200)
    values[0, :, :50] = np.nan
    transform = _lattice()
    files = _write(tmp_path / "hot.tif", values, transform, rule="nearest")
    facts = raster_facts(files)
    assert facts is not None and facts.rule == "nearest"
    assert facts.percentiles[0] == facts.vmin and len(facts.percentiles) == 101
    x, y = _tile_of(transform, 100, 100, 8)
    png = render_tile(files, facts, 8, x, y)
    assert png is not None
    painted = decode_tile(png, facts)
    painted = painted[np.isfinite(painted)]
    # nearest picks cells' own values: each is an integer, never a block's mean
    assert painted.size > 0
    assert np.abs(painted - np.round(painted)).max() <= facts.step


def test_png_has_no_alpha(tmp_path: Path) -> None:
    values = np.ones((1, 10, 10), dtype=np.float32)
    transform = _lattice()
    files = _write(tmp_path / "a.tif", values, transform, rule="mean")
    facts = raster_facts(files)
    assert facts is not None
    x, y = _tile_of(transform, 5, 5, 8)
    png = render_tile(files, facts, 8, x, y)
    assert png is not None and png[:8] == b"\x89PNG\r\n\x1a\n"
    assert png[25] == 2  # IHDR colour type 2: truecolour, no alpha


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_facts_are_the_summary_of_the_bands_float32_values(
    tmp_path: Path, dtype: type[np.floating]
) -> None:
    """The codes are of float32 values, so are the facts they count from: of a
    float32 grid raster and of a float64 composite alike."""
    rng = np.random.default_rng(7)
    values = rng.gamma(2.0, 3.0, size=(1, 60, 70)).astype(dtype)
    values[0, :5] = np.nan
    facts = raster_facts(_write(tmp_path / "v.tif", values, _lattice(), rule="mean"))
    assert facts is not None
    finite = values[np.isfinite(values)].astype(np.float32).astype(np.float64)
    assert facts.vmin == float(finite.min())
    assert facts.percentiles == np.quantile(finite, np.linspace(0, 1, 101)).tolist()
