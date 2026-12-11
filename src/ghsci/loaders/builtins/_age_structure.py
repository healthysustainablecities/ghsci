"""WorldPop R2025A age structure: 1 km, constrained, one file per country, year and
age band, both sexes together (https://doi.org/10.5258/SOTON/WP00842, CC BY 4.0).

The data server honours no Range request, so a country's files are downloaded whole,
once per deployment; a region then reads its window of them.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import numpy.typing as npt

from ghsci.loaders._download import DownloadHTTPError
from ghsci.loaders.builtins._population_fetch import (
    _download_worldpop_member,
    _valid,
    _window_clip_to_4326,
)
from ghsci.retrying import RetryPolicy, retry_transient

RELEASE = "R2025A"
#: The shared download store's folder the files are kept in.
NAMESPACE = "worldpop_age_structure"
LAST_YEAR = 2030

URL = (
    "https://data.worldpop.org/GIS/AgeSex_structures/Global_2015_2030/R2025A/"
    "{year}/{iso3u}/v1/1km_ua/constrained/"
    "{iso3l}_t_{age:02d}_{year}_CN_1km_R2025A_UA_v1.tif"
)
#: The release's total population on the same grid: legacy divides the ages by its
#: product's own total (``legacy:1545``), not by their sum.
TOTAL_URL = (
    "https://data.worldpop.org/GIS/Population/Global_2015_2030/R2025A/"
    "{year}/{iso3u}/v1/1km_ua/constrained/"
    "{iso3l}_pop_{year}_CN_1km_R2025A_UA_v1.tif"
)
#: A country's total population file, among its age bands' files.
TOTAL = "total"
#: A file is a few MB. Its server can stall mid-file, and a stalled file would otherwise
#: lose the country's others, which are only kept together.
_TIMEOUT_S = 60.0
_RETRY = RetryPolicy(max_attempts=5, initial_delay_seconds=5.0)

#: The age bands, by the first age of each, summed into four groups.
_UNDER_5 = (0, 1)
_5_TO_14 = (5, 10)
_15_TO_64 = tuple(range(15, 65, 5))
_65_AND_OVER = tuple(range(65, 95, 5))
_GROUPS = (_UNDER_5, _5_TO_14, _15_TO_64, _65_AND_OVER)


def _download(url: str, dest: Path) -> None:
    retry_transient(
        lambda: _download_worldpop_member(url, dest, timeout_s=_TIMEOUT_S),
        policy=_RETRY,
        retry_on=httpx.TransportError,
    )


def slot(iso3: str, year: int, base: Path) -> tuple[str, Path, dict[int | str, str]]:
    """A country's cache key, landing dir under ``base``, and file per age band, then
    the total population's (``TOTAL``)."""
    from ghsci.loaders import _artifact_cache as ac

    key = ac.fingerprint(NAMESPACE, RELEASE, TOTAL_URL, iso3, year)
    names: dict[int | str, str] = {
        age: f"{iso3}_{age:02d}_{year}.tif" for group in _GROUPS for age in group
    }
    return key, base / key[:16], names | {TOTAL: f"{iso3}_pop_{year}.tif"}


def _url(member: int | str, iso3: str, year: int) -> str:
    if member == TOTAL:
        return TOTAL_URL.format(year=year, iso3u=iso3, iso3l=iso3.lower())
    return URL.format(year=year, iso3u=iso3, iso3l=iso3.lower(), age=member)


def national_files(
    iso3: str,
    year: int,
    *,
    base: Path,
    cache_catalog_path: Path | None,
    cache_enabled: bool,
    force: bool,
) -> dict[int | str, Path] | None:
    """A country's file per age band and its total population's (``slot``), kept under ``base``, or ``None`` when WorldPop
    publishes none (the Vatican, which every Rome region reaches). ``force``
    downloads them again."""
    from ghsci.loaders import _artifact_cache as ac

    key, landing, names = slot(iso3, year, base)

    def build(staging: Path) -> None:
        for member, name in names.items():
            _download(_url(member, iso3, year), staging / name)

    try:
        cached = ac.get_or_build_cached_at(
            cache_enabled=cache_enabled,
            cache_catalog_path=cache_catalog_path,
            landing_dir=landing,
            members=list(names.values()),
            build=build,
            artifact_key=key,
            artifact_kind=NAMESPACE,
            producer="ghsci.loaders.urban_heat",
            producer_version="1",
            input_manifest={
                "release": RELEASE,
                "iso3": iso3,
                "year": year,
                "total": TOTAL_URL,
            },
            force=force,
        )
    except DownloadHTTPError as exc:
        if exc.status_code != 404:
            raise
        return None
    return {member: cached.root_path / name for member, name in names.items()}


def age_groups(
    countries: list[dict[int | str, Path]], bbox: tuple[float, float, float, float]
) -> tuple[npt.NDArray[np.float32], dict[str, Any]]:
    """People under 5, 5 to 14, 15 to 64 and 65 and over, a band each, then the total
    population, over ``bbox`` (lon/lat) on WorldPop's own pixels, and their raster
    profile. Nobody lives where the constrained product has no value: 0 in the age
    groups, no value (NaN) in the total, which is how legacy's recipe tells the two
    apart."""
    import rasterio

    bands: list[npt.NDArray[np.float32]] = []
    profile: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as tmp:
        clip = Path(tmp) / "clip.tif"
        for group in _GROUPS:
            people: npt.NDArray[np.float32] | None = None
            for age in group:
                _window_clip_to_4326([files[age] for files in countries], bbox, clip)
                with rasterio.open(clip) as src:
                    data = src.read(1)
                    count = np.where(_valid(data, src.nodata), data, 0).astype(
                        np.float32
                    )
                    profile = {
                        "driver": "GTiff",
                        "width": src.width,
                        "height": src.height,
                        "crs": src.crs,
                        "transform": src.transform,
                    }
                people = count if people is None else people + count
            bands.append(np.asarray(people))
        _window_clip_to_4326([files[TOTAL] for files in countries], bbox, clip)
        with rasterio.open(clip) as src:
            data = src.read(1)
            total = np.where(_valid(data, src.nodata), data, np.nan)
            bands.append(total.astype(np.float32))
    return np.stack(bands), profile | {"dtype": "float32", "count": len(bands)}


def rates(
    means: npt.NDArray[np.float64],
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """From each geometry's mean of the four groups: the share aged under 5 or 65 and
    over, in percent, and the children (under 15) per 100 people aged 15 to 64. NaN
    where nobody lives."""

    def per_100(part: npt.NDArray[np.float64], whole: npt.NDArray[np.float64]) -> Any:
        return np.divide(
            100 * part, whole, out=np.full_like(part, np.nan), where=whole > 0
        )

    under_5, school, working, old = means.T
    return (
        per_100(under_5 + old, under_5 + school + working + old),
        per_100(under_5 + school, working),
    )
