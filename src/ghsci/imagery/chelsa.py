"""The hot season from CHELSA V2.1's 1981-2010 monthly maximum air temperature (CC0).

The four consecutive months with the highest mean over the region. It is air temperature,
which is what heat does to people, and a climatology, so the season does not move with
one year's weather. Only the order of the months is used: CHELSA's levels sit a few
degrees under recent years.
"""

from __future__ import annotations

import json
import math
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from ghsci._hashing import canonical_digest
from ghsci.imagery.read import read_with_retry
from ghsci.imagery.zonal import zonal

URL = (
    "https://os.zhdk.cloud.switch.ch/chelsav2/GLOBAL/climatologies/1981-2010/tasmax/"
    "CHELSA_tasmax_{month:02d}_1981-2010_V.2.1.tif"
)
#: The release and the variable read: a release does not change, so what is kept under
#: it is never read again.
VERSION = "V.2.1/1981-2010/tasmax"
SEASON_MONTHS = 4
_KEPT = "tasmax.json"


def monthly_tasmax(region: Any) -> list[float]:
    """January to December, the coverage-weighted mean over ``region`` (EPSG:4326). It
    comes in the file's units: exactextract applies the file's scale and offset."""

    def month_mean(src: Any) -> float:
        return float(zonal(src, [region], ["mean"])["mean"].iloc[0])

    return [
        read_with_retry(URL.format(month=month), month_mean) for month in range(1, 13)
    ]


def kept_monthly_tasmax(
    region: Any,
    *,
    cache_dir: Path | None,
    catalog_path: Path | None,
    cache_enabled: bool,
) -> list[float]:
    """``monthly_tasmax``, read once per region: kept in the shared download store
    under ``cache_dir`` by the region's exact shape and ``VERSION``. With no
    ``cache_dir``, or the cache off, it is read every time.

    A month with no temperature stops here, and is not kept: on a layer's feature it
    would never compare equal to itself, and the season would be a guess."""
    from ghsci.loaders import _artifact_cache as ac

    def checked(monthly: list[float]) -> list[float]:
        if len(monthly) != 12:
            raise ValueError(f"CHELSA gave {len(monthly)} monthly means, not 12")
        for month, mean in enumerate(monthly, start=1):
            if not math.isfinite(mean):
                raise ValueError(
                    f"CHELSA has no temperature over the region for month {month}, so "
                    "the hot season cannot be found from the climate. Set the months "
                    "in the project (urban_heat.season: fixed, with "
                    "season_start_month)."
                )
        return monthly

    def keep(staging: Path) -> None:
        (staging / _KEPT).write_text(json.dumps(checked(monthly_tasmax(region))))

    # with the cache off nothing is written to the shared store, as for any download
    if cache_dir is None or not cache_enabled:
        return checked(monthly_tasmax(region))
    key = canonical_digest({"chelsa": VERSION, "region": region.wkb_hex})

    def kept(*, again: bool) -> list[float]:
        landing = ac.get_or_build_cached_at(
            cache_enabled=True,
            cache_catalog_path=catalog_path,
            landing_dir=Path(cache_dir) / key[:16],
            members=[_KEPT],
            build=keep,
            artifact_key=key,
            artifact_kind="chelsa_monthly_tasmax",
            producer="ghsci.imagery.chelsa",
            producer_version=VERSION,
            input_manifest={"release": VERSION},
            force=again,
        )
        # checked as read back: a kept file is only as good as what it holds
        return checked(
            [float(m) for m in json.loads((landing.root_path / _KEPT).read_text())]
        )

    try:
        return kept(again=False)
    except ValueError:
        # a damaged kept file (JSON's own error is a ValueError too) is read once
        # more from CHELSA; a month CHELSA does not have raises again from there
        return kept(again=True)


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


def hot_season(
    start_month: int, monthly: list[float] | None, year: int, today: date
) -> tuple[str, str, int]:
    """The hot season of ``year`` that has ended by ``today``: its first day, the day
    after its last, and its first month, which is the climate's when ``monthly`` is
    given and ``start_month`` otherwise."""
    if monthly is not None:
        start_month = hottest_start_month(monthly)
    first, after = season_window(start_month, year, today)
    return first.isoformat(), after.isoformat(), start_month
