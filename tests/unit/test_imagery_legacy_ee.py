"""The ``legacy_ee`` NDVI raster, rule by rule on synthetic scenes (ADR 0019). Its seven
reference runs are ``test_legacy_ee_fixtures.py``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from ghsci.imagery import legacy_ee
from ghsci.imagery.legacy_ee import _band, _pyramid_40m
from ghsci.imagery.read import Grid
from ghsci.loaders.builtins.greenness import GreennessLoader
from tests._support import sentinel2 as s2

pytestmark = pytest.mark.unit


@pytest.fixture
def scenes(tmp_path: Path) -> dict[str, dict[str, Any]]:
    """The two scenes by id: ``S2A_a`` clear, ``S2B_b`` cloudy over its west half."""
    return {item["id"]: item for item in s2.scenes(tmp_path)}


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    objects = {
        s2.classi_key("S2A_a"): s2.classi(west_flagged=False),
        s2.classi_key("S2B_b"): s2.classi(west_flagged=True),
    }
    monkeypatch.setattr(httpx, "get", s2.fake_bucket(objects))
    return objects


GRID = Grid(
    crs=s2.CRS,
    west=s2.WEST,
    north=s2.NORTH,
    res=legacy_ee.RESOLUTION_M,
    width=8,
    height=8,
)


def test_a_40_m_block_averages_its_valid_clamped_reflectances() -> None:
    item = {
        "assets": {"red": {"raster:bands": [{"scale": s2.SCALE, "offset": s2.OFFSET}]}}
    }
    dn = np.zeros((4, 12), np.uint16)
    dn[0, :2] = 1500  # 0.05
    dn[1, :2] = 3000  # 0.2
    dn[0, 4] = 500  # -0.05: S2_SR_HARMONIZED holds 0
    dn[0, 5] = 1100  # 0.01
    levels = _pyramid_40m(item, "red", dn)
    assert levels.shape == (1, 3)
    assert levels[0, 0] == pytest.approx(0.125)  # four valid of sixteen
    assert levels[0, 1] == pytest.approx(0.005)
    assert np.isnan(levels[0, 2])  # no valid pixel: masked, not 0


def test_each_output_pixel_takes_the_block_under_its_centre(tmp_path: Path) -> None:
    rows, cols = np.mgrid[: s2.SIZE, : s2.SIZE]
    dn = (2000 + 10 * cols + 100 * rows).astype(np.uint16)
    item = {
        "assets": {
            "nir": {
                "href": s2._tif(tmp_path / "nir.tif", dn),
                "raster:bands": [{"scale": s2.SCALE, "offset": s2.OFFSET}],
            }
        }
    }
    x = np.array([25.0, 75.0, 125.0, 375.0])
    y = np.array([25.0, 25.0, 75.0, 375.0])
    block_col, block_row = np.array([0, 1, 3, 9]), np.array([0, 0, 1, 9])
    mean_dn = 2000 + 10 * (4 * block_col + 1.5) + 100 * (4 * block_row + 1.5)
    np.testing.assert_allclose(
        _band(item, "nir", x, y), mean_dn * s2.SCALE + s2.OFFSET, rtol=1e-9
    )


def test_qa60_masks_at_each_centre(
    scenes: dict[str, dict[str, Any]], bucket: dict[str, bytes]
) -> None:
    read = legacy_ee.scene_reader(GRID, [])
    clear = read(scenes["S2A_a"])
    cloudy = read(scenes["S2B_b"])
    assert clear is not None and cloudy is not None
    (ndvi, usable), (cloudy_ndvi, cloudy_usable) = clear[0], cloudy[0]
    assert usable.all()
    np.testing.assert_allclose(ndvi[:, 3], 2 / 3, rtol=1e-3)
    np.testing.assert_allclose(ndvi[:, 4], 0.0, atol=1e-3)
    # opaque 0-120 m, cirrus 120-180 m; centres at 25, 75, ... 375 m
    assert (~cloudy_usable)[:, :4].all() and cloudy_usable[:, 4:].all()
    np.testing.assert_allclose(cloudy_ndvi[:, 4:], 1 / 3, rtol=1e-3)


@pytest.mark.parametrize(
    ("sensed", "unmasked"),
    [
        ("2022-01-24", False),
        ("2022-01-25", True),
        ("2023-06-01", True),
        ("2024-02-27", True),
        ("2024-02-28", False),
    ],
)
def test_qa60_is_empty_between_its_two_dates(
    scenes: dict[str, dict[str, Any]],
    bucket: dict[str, bytes],
    sensed: str,
    unmasked: bool,
) -> None:
    item = scenes["S2B_b"]
    item["properties"]["datetime"] = f"{sensed}T10:00:00Z"
    result = legacy_ee.scene_reader(GRID, [])(item)
    assert result is not None
    assert result[0][1].all() == unmasked


def test_a_scene_with_no_mask_is_left_out_and_named(
    scenes: dict[str, dict[str, Any]], bucket: dict[str, bytes]
) -> None:
    bucket.clear()
    without_mask: list[str] = []
    assert legacy_ee.scene_reader(GRID, without_mask)(scenes["S2B_b"]) is None
    assert without_mask == ["S2B_b"]


def test_a_product_under_another_generation_lends_its_mask(
    scenes: dict[str, dict[str, Any]], bucket: dict[str, bytes]
) -> None:
    flagged = bucket[s2.classi_key("S2B_b")]
    bucket.clear()
    bucket[s2.classi_key("generation_2")] = flagged
    result = legacy_ee.scene_reader(GRID, [])(scenes["S2B_b"])
    assert result is not None
    assert not result[0][1].all()


def test_a_fully_flagged_scene_reads_no_band(
    scenes: dict[str, dict[str, Any]],
    bucket: dict[str, bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(legacy_ee, "_flagged", lambda *_: np.ones(GRID.shape, bool))
    monkeypatch.setattr(legacy_ee, "read_with_retry", None)
    assert legacy_ee.scene_reader(GRID, [])(scenes["S2A_a"]) is None


def _loader_inputs(region_m: float, park: tuple[float, float]) -> tuple[Any, ...]:
    region = s2.feature("region", "project_region", s2.utm_box(0, region_m))
    space = s2.feature("open_space", "open_space_1", s2.utm_box(*park))
    upstreams = {
        "region": s2.upstream("region", [region]),
        "open_space": s2.upstream("open_space", [space]),
        "raster_grid": s2.upstream("raster_grid", []),
    }
    return upstreams, region.id, space.id


def test_the_loader_builds_the_replica_on_the_regions_50_m_grid(
    tmp_path: Path, bucket: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), []))
    upstreams, region, park = _loader_inputs(400, (50, 150))
    context = s2.context(tmp_path, method="legacy_ee", metric_crs=s2.CRS)
    batch = GreennessLoader().derive(context, upstreams)
    values = {
        (o.feature_id, o.attribute_key): o.value_numeric for o in batch.observations
    }
    assert values[park, "ndvi_mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert values[park, "ndvi_valid_share"] == 1.0
    assert values[park, "ndvi_green"] == 1.0
    assert values[region, "green_share"] == pytest.approx(0.5, abs=0.02)
    details = batch.details_json
    assert details["method"] == "legacy_ee"
    assert (details["crs"], details["resolution_m"]) == (s2.CRS, 50.0)
    assert details["scenes_with_clear_pixels"] == 2
    assert details["scenes_without_cloud_mask"] == []


def test_the_replica_sees_nothing_beyond_the_region(
    tmp_path: Path, bucket: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(httpx, "post", s2.fake_search(s2.scenes(tmp_path), []))
    upstreams, _, park = _loader_inputs(200, (250, 350))
    context = s2.context(tmp_path, method="legacy_ee", metric_crs=s2.CRS)
    batch = GreennessLoader().derive(context, upstreams)
    flags = {
        o.attribute_key: o.quality_flag
        for o in batch.observations
        if o.feature_id == park
    }
    assert flags == dict.fromkeys(
        ("ndvi_mean", "ndvi_valid_share", "ndvi_green"), "null"
    )
