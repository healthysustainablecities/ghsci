"""The hot season from CHELSA V2.1's 1981-2010 monthly maximum air temperature (CC0).

The four consecutive months with the highest mean over the region. It is air temperature,
which is what heat does to people, and a climatology, so the season does not move with
one year's weather. Only the order of the months is used: CHELSA's levels sit a few
degrees under recent years.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np
from rasterio.features import geometry_mask, geometry_window

from ghsci.imagery.read import read_with_retry

URL = (
    "https://os.zhdk.cloud.switch.ch/chelsav2/GLOBAL/climatologies/1981-2010/tasmax/"
    "CHELSA_tasmax_{month:02d}_1981-2010_V.2.1.tif"
)
SEASON_MONTHS = 4


def monthly_tasmax(region: Any) -> list[float]:
    """January to December, the mean over ``region`` (EPSG:4326), in the file's units."""

    def month_mean(src: Any) -> float:
        window = geometry_window(src, [region])
        values = src.read(1, window=window, masked=True).astype(np.float64)
        inside = geometry_mask(
            [region],
            values.shape,
            src.window_transform(window),
            all_touched=True,
            invert=True,
        )
        return float(values[inside].mean() * src.scales[0] + src.offsets[0])

    return [
        read_with_retry(URL.format(month=month), month_mean) for month in range(1, 13)
    ]


def hottest_start_month(monthly: list[float]) -> int:
    """The first month (1-12) of the hottest season, which may run into January."""
    seasons = [
        np.mean([monthly[(start + i) % 12] for i in range(SEASON_MONTHS)])
        for start in range(12)
    ]
    return int(np.argmax(seasons)) + 1


def season_window(start_month: int, year: int, today: date) -> tuple[date, date]:
    """The season from ``start_month`` of ``year``, or the last one that has ended
    (a season under way is a different composite); the end is the day after it."""

    def window(start_year: int) -> tuple[date, date]:
        months = start_month - 1 + SEASON_MONTHS
        return (
            date(start_year, start_month, 1),
            date(start_year + months // 12, months % 12 + 1, 1),
        )

    while window(year)[1] > today:
        year -= 1
    return window(year)
