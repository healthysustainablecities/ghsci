"""Legacy's hot season: Terra's daily day-time temperature, the five years before."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from ghsci.imagery import modis

pytestmark = pytest.mark.unit

CRS = "EPSG:32628"
#: Two 1 km pixels side by side, west then east.
REGION = box(400_000, 3_100_000, 402_000, 3_101_000)


@pytest.fixture(autouse=True)
def _unsigned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(modis.planetary, "signed", lambda href: href)


def _item(
    tmp_path: Path, name: str, month: int, west: int, east: int
) -> dict[str, Any]:
    path = tmp_path / f"{name}.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=2,
        height=1,
        count=1,
        dtype="uint16",
        crs=CRS,
        transform=from_origin(400_000, 3_101_000, 1000, 1000),
    ) as dst:
        dst.write(np.array([[west, east]], np.uint16), 1)
    return {
        "id": name,
        "properties": {"start_datetime": f"2022-{month:02d}-10T00:00:00Z"},
        "assets": {"LST_Day_1km": {"href": str(path)}},
    }


def _year(tmp_path: Path, **pixels: tuple[int, int]) -> list[dict[str, Any]]:
    """An item a month, 14000 on both pixels unless ``pixels`` says otherwise for
    ``m<month>``."""
    return [
        _item(tmp_path, f"MOD11A1.base.{m}", m, *pixels.get(f"m{m}", (14000, 14000)))
        for m in range(1, 13)
    ]


def _searched(
    monkeypatch: pytest.MonkeyPatch,
    satellites: dict[int, tuple[str, ...]],
    without: tuple[int, int] | None = None,
) -> list[dict[str, Any]]:
    """The catalogue: an item a month from each of a year's ``satellites``, but none in
    the (year, month) ``without``."""
    asked: list[dict[str, Any]] = []

    def search(
        url: str, body: dict[str, Any], timeout_s: float
    ) -> list[dict[str, Any]]:
        asked.append(body)
        year = int(body["datetime"][:4])
        return [
            {
                "id": f"{satellite}.A{year}{month:02d}",
                "properties": {
                    "platform": "",
                    "start_datetime": f"{year}-{month:02d}-10T00:00:00Z",
                },
            }
            for month in range(1, 13)
            for satellite in satellites[year]
            if (year, month) != without
        ]

    monkeypatch.setattr(modis.stac, "search", search)
    return asked


def test_only_terra_is_kept_whatever_platform_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    years = dict.fromkeys(range(2020, 2025), ("MOD11A1", "MYD11A1"))
    asked = _searched(monkeypatch, years)
    found = modis.search((-15.6, 28.0, -15.3, 28.2), 2025)
    assert [item["id"] for item in found] == [
        f"MOD11A1.A{y}{m:02d}" for y in years for m in range(1, 13)
    ]
    assert [body["datetime"] for body in asked] == [
        f"{y}-01-01/{y}-12-31" for y in range(2020, 2025)
    ]
    assert {body["limit"] for body in asked} == {1000}


def test_a_year_with_no_item_is_refused_naming_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    years = dict.fromkeys(range(2020, 2024), ("MOD11A1",)) | {2024: ("MYD11A1",)}
    _searched(monkeypatch, years)
    with pytest.raises(ValueError, match="2024") as refused:
        modis.search((-15.6, 28.0, -15.3, 28.2), 2025)
    assert "2023" not in str(refused.value)


def test_a_month_missing_from_one_year_is_refused_naming_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The year before a target year still running, or the year Terra stops: its late
    months would be the hottest day of four years, not five."""
    years = dict.fromkeys(range(2020, 2025), ("MOD11A1",))
    _searched(monkeypatch, years, without=(2024, 11))
    with pytest.raises(ValueError, match="2024-11") as refused:
        modis.search((-15.6, 28.0, -15.3, 28.2), 2025)
    assert "2024-10" not in str(refused.value)


def test_a_month_with_no_temperature_is_refused_not_ranked(tmp_path: Path) -> None:
    """Every day of December reads no value over the region (polar night): a season
    picked around it would be picked by where the gap falls."""
    with pytest.raises(ValueError, match="December"):
        modis.monthly_day_max(_year(tmp_path, m12=(0, 0)), REGION, REGION, CRS)


def test_a_month_is_the_mean_of_each_pixels_maximum(tmp_path: Path) -> None:
    items = [
        *_year(tmp_path, m7=(15000, 15200)),
        _item(tmp_path, "MOD11A1.second", 7, 15100, 0),
    ]
    monthly = modis.monthly_day_max(items, REGION, REGION, CRS)
    assert len(monthly) == 12
    assert monthly[6] == pytest.approx(np.mean([302 - 273.15, 304 - 273.15]))
    assert monthly[0] == pytest.approx(280 - 273.15)


def test_a_zero_is_no_value_not_a_cold_day(tmp_path: Path) -> None:
    monthly = modis.monthly_day_max(_year(tmp_path, m3=(0, 15000)), REGION, REGION, CRS)
    assert monthly[2] == pytest.approx(300 - 273.15)


def test_only_pixels_centred_in_the_simplified_region_count(tmp_path: Path) -> None:
    west_only = box(400_000, 3_100_000, 401_000, 3_101_000)
    monthly = modis.monthly_day_max(
        _year(tmp_path, m5=(15000, 16000)), REGION, west_only, CRS
    )
    assert monthly[4] == pytest.approx(300 - 273.15)


def test_a_region_smaller_than_a_pixel_takes_every_pixel(tmp_path: Path) -> None:
    corner = box(400_000, 3_100_000, 400_100, 3_100_100)
    monthly = modis.monthly_day_max(
        _year(tmp_path, m5=(15000, 16000)), REGION, corner, CRS
    )
    assert monthly[4] == pytest.approx(np.mean([300 - 273.15, 320 - 273.15]))


def test_the_season_starts_the_hottest_four_months_and_can_cross_the_year() -> None:
    monthly = [30.0, 29, 20, 10, 5, 0, 0, 5, 10, 20, 28, 31]
    assert modis.season(monthly, 2025) == ("2025-11-01", "2026-03-01")
    assert modis.season(monthly[6:] + monthly[:6], 2025) == ("2025-05-01", "2025-09-01")


# --- the season, kept ----------------------------------------------------------------


def _counted(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """``search`` and ``monthly_day_max`` replaced: each read is counted, and gives the
    year in January."""
    reads: list[int] = []

    def search(bbox: tuple[float, ...], year: int) -> list[dict[str, Any]]:
        reads.append(year)
        return [{"id": str(year)}]

    def monthly(items: list[dict[str, Any]], *args: Any, **kwargs: Any) -> list[float]:
        return [float(items[0]["id"])] + [0.0] * 11

    monkeypatch.setattr(modis, "search", search)
    monkeypatch.setattr(modis, "monthly_day_max", monthly)
    return reads


def test_the_season_is_read_once_per_region_and_year(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = _counted(monkeypatch)
    first = modis.kept(tmp_path, REGION, REGION, CRS, 2025)
    again = modis.kept(tmp_path, REGION, REGION, CRS, 2025)
    assert first == again == [2025.0] + [0.0] * 11
    assert reads == [2025]


def test_fresh_sources_read_the_season_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = _counted(monkeypatch)
    modis.kept(tmp_path, REGION, REGION, CRS, 2025)
    modis.kept(tmp_path, REGION, REGION, CRS, 2025, refresh=True)
    assert reads == [2025, 2025]


def test_another_year_or_region_is_another_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = _counted(monkeypatch)
    other = box(410_000, 3_100_000, 412_000, 3_101_000)
    assert modis.kept(tmp_path, REGION, REGION, CRS, 2025)[0] == 2025.0
    assert modis.kept(tmp_path, REGION, REGION, CRS, 2026)[0] == 2026.0
    modis.kept(tmp_path, other, other, CRS, 2025)
    assert reads == [2025, 2026, 2025]


def test_without_a_folder_nothing_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    reads = _counted(monkeypatch)
    modis.kept(None, REGION, REGION, CRS, 2025)
    modis.kept(None, REGION, REGION, CRS, 2025)
    assert reads == [2025, 2025]


def test_a_month_is_read_at_the_given_scale(tmp_path: Path) -> None:
    """Legacy reduces at its grid's scale: a 100 m region's mean counts the 100 m
    pixels inside it, where 1 km has none and takes every pixel."""
    narrow = box(400_000, 3_100_000, 400_400, 3_101_000)
    items = _year(tmp_path, m5=(15000, 16000))
    at_1km = modis.monthly_day_max(items, REGION, narrow, CRS)
    at_100m = modis.monthly_day_max(items, REGION, narrow, CRS, scale_m=100.0)
    assert at_1km[4] == pytest.approx(np.mean([300 - 273.15, 320 - 273.15]))
    assert at_100m[4] == pytest.approx(300 - 273.15)


def test_another_scale_is_another_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = _counted(monkeypatch)
    modis.kept(tmp_path, REGION, REGION, CRS, 2025)
    modis.kept(tmp_path, REGION, REGION, CRS, 2025, scale_m=100.0)
    modis.kept(tmp_path, REGION, REGION, CRS, 2025, scale_m=100.0)
    assert reads == [2025, 2025]
