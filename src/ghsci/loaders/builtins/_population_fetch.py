"""Auto-fetch a population raster for an AOI from a remote service.

Used by ``RasterGridLoader.resolve_runtime_params`` (Mode B) when the population
source is configured with a ``fetch`` spec instead of an uploaded ``source_path``
— mirroring OsmLoader's Mode A / Mode B. Each provider downloads the data and
ALWAYS returns a local **EPSG:4326 GeoTIFF clipped to the AOI**, so the loader's
existing pixel-vectorize path is unchanged.

Providers (verified June 2026):

- **WorldPop** — per-country 100 m GeoTIFFs, WGS84. The data server does NOT
  honour HTTP Range requests (a ``Range`` GET returns the full file), so a
  ``/vsicurl`` windowed read is impossible: we download the whole country file
  once (cached, shared across projects), then window the AOI locally. Variants:
  ``constrained`` → R2025A (latest, 2015-2030); ``unconstrained`` → the 2000-2020
  UN-adjusted product (R2025A has no unconstrained 100 m).
- **GHSL** — implemented in a later slice (see ``_fetch_ghsl``).

Caching is a content-addressed file under ``<cache_dir>``: the big country
download lands in ``_src/`` (keyed by provider+variant+iso3+year) and the small
AOI clip the loader reads is keyed additionally by a bbox hash. Both use a
``.part`` temp + atomic rename so concurrent applies don't corrupt a partial.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

# ---------------------------------------------------------------------------
# Spec.
# ---------------------------------------------------------------------------

Provider = Literal["worldpop", "ghsl"]
WorldPopVariant = Literal["constrained", "unconstrained"]


class PopulationFetchSpec(BaseModel):
    """Population auto-fetch intent. Lives in
    ``sources.population.params.fetch``; the resolver injects ``year`` from the
    project ``target_year``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: Provider
    year: int | None = None
    """Target year; the resolver injects ``project_config.target_year``. Clamped
    to each provider's available range at fetch time."""
    variant: WorldPopVariant = "constrained"
    """WorldPop only (GHSL ignores it). ``constrained`` = population on
    detected built-up areas (default, better for urban density)."""
    force_refetch: bool = False
    """Bypass the on-disk cache and re-download."""
    timeout_s: float = 600.0
    """Per-request httpx timeout for the (large) country download."""


# ---------------------------------------------------------------------------
# Provider constants (verified against live endpoints, June 2026).
# ---------------------------------------------------------------------------

# WorldPop per-country GeoTIFF URL templates. {iso3u} = uppercase ISO3 (path),
# {iso3l} = lowercase (filename), {year} = 4-digit year.
_WORLDPOP_CONSTRAINED_URL = (
    "https://data.worldpop.org/GIS/Population/Global_2015_2030/R2025A/"
    "{year}/{iso3u}/v1/100m/constrained/"
    "{iso3l}_pop_{year}_CN_100m_R2025A_v1.tif"
)
_WORLDPOP_UNCONSTRAINED_URL = (
    "https://data.worldpop.org/GIS/Population/Global_2000_2020/"
    "{year}/{iso3u}/{iso3l}_ppp_{year}_UNadj.tif"
)
# Inclusive available-year ranges per variant.
_WORLDPOP_YEARS: dict[WorldPopVariant, tuple[int, int]] = {
    "constrained": (2015, 2030),
    "unconstrained": (2000, 2020),
}

# GHSL GHS-POP R2023A published epochs (5-year; 2025/2030 are projection
# products). Used by the slice-3 GHSL fetch.
_GHSL_EPOCHS: tuple[int, ...] = (
    1975,
    1980,
    1985,
    1990,
    1995,
    2000,
    2005,
    2010,
    2015,
    2020,
    2025,
    2030,
)

_DOWNLOAD_CHUNK = 1 << 20  # 1 MiB


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested without network).
# ---------------------------------------------------------------------------


def alpha2_to_alpha3(alpha2: str) -> str:
    """ISO 3166-1 alpha-2 -> alpha-3 (e.g. ``"ES"`` -> ``"ESP"``). Raises
    ``ValueError`` on an unknown / malformed code."""
    import pycountry

    country = pycountry.countries.get(alpha_2=alpha2.upper())
    if country is None:
        raise ValueError(
            f"unknown ISO 3166-1 alpha-2 country code {alpha2!r}; cannot resolve "
            "the WorldPop per-country file (set project.country to a valid code)"
        )
    return str(country.alpha_3)


def _clamp_year(year: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, year))


def nearest_ghsl_epoch(year: int) -> int:
    """Nearest published GHSL epoch to ``year`` (clamped to 1975..2030). 2025 and
    2030 are valid published projection products, so e.g. 2024 -> 2025."""
    clamped = _clamp_year(year, _GHSL_EPOCHS[0], _GHSL_EPOCHS[-1])
    return min(_GHSL_EPOCHS, key=lambda e: (abs(e - clamped), e))


def bbox_key(bbox: tuple[float, float, float, float]) -> str:
    """Stable short cache key for an AOI bbox (6-decimal rounding -> sha256)."""
    material = "|".join(f"{c:.6f}" for c in bbox)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]


def worldpop_url(variant: WorldPopVariant, iso3: str, year: int) -> str:
    template = (
        _WORLDPOP_CONSTRAINED_URL
        if variant == "constrained"
        else _WORLDPOP_UNCONSTRAINED_URL
    )
    return template.format(year=year, iso3u=iso3.upper(), iso3l=iso3.lower())


# ---------------------------------------------------------------------------
# Network + raster I/O.
# ---------------------------------------------------------------------------


def _download_to_cache(url: str, dest: Path, *, timeout_s: float) -> None:
    """Stream ``url`` to ``dest`` (skip if it already exists). Writes to a
    ``.part`` temp then atomically renames, so a concurrent apply never sees a
    truncated file. Raises ``RuntimeError`` with the URL on a non-200."""
    import httpx

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + f".part-{id(url):x}")
    try:
        with httpx.stream(
            "GET", url, follow_redirects=True, timeout=timeout_s
        ) as response:
            if response.status_code != 200:
                raise RuntimeError(
                    f"population fetch failed: HTTP {response.status_code} for {url}"
                )
            with part.open("wb") as fh:
                for chunk in response.iter_bytes(_DOWNLOAD_CHUNK):
                    fh.write(chunk)
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)


def _window_clip_to_4326(
    src_path: Path, bbox: tuple[float, float, float, float], out_path: Path
) -> None:
    """Window ``bbox`` (lon/lat) out of the local WGS84 raster ``src_path`` and
    write the clip to ``out_path`` as a GeoTIFF. Pads the window ~2 px and clamps
    it to the raster extent; raises ``ValueError`` if the AOI doesn't overlap."""
    import rasterio  # type: ignore[import-untyped]
    from rasterio.windows import Window, from_bounds  # type: ignore[import-untyped]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    part = out_path.with_suffix(out_path.suffix + f".part-{id(out_path):x}")
    try:
        with rasterio.open(src_path) as src:
            window = from_bounds(*bbox, transform=src.transform)
            # Pad ~2 px so edge pixels aren't lost, then clamp to the raster.
            col_off = int(window.col_off) - 2
            row_off = int(window.row_off) - 2
            width = int(window.width) + 4
            height = int(window.height) + 4
            col_off_c = max(0, col_off)
            row_off_c = max(0, row_off)
            col_end = min(src.width, col_off + width)
            row_end = min(src.height, row_off + height)
            if col_end <= col_off_c or row_end <= row_off_c:
                raise ValueError(
                    f"population raster {src_path.name} does not overlap the "
                    f"project AOI {bbox}"
                )
            clamped = Window(
                col_off_c, row_off_c, col_end - col_off_c, row_end - row_off_c
            )
            data = src.read(window=clamped)
            profile = src.profile.copy()
            profile.update(
                height=int(clamped.height),
                width=int(clamped.width),
                transform=src.window_transform(clamped),
                driver="GTiff",
                compress="deflate",
            )
            with rasterio.open(part, "w", **profile) as dst:
                dst.write(data)
        part.replace(out_path)
    finally:
        part.unlink(missing_ok=True)


def _fetch_worldpop(
    spec: PopulationFetchSpec,
    iso3: str,
    bbox: tuple[float, float, float, float],
    cache_dir: Path,
) -> Path:
    if spec.year is None:  # pragma: no cover - resolver always injects year
        raise ValueError("PopulationFetchSpec.year must be set before fetching")
    lo, hi = _WORLDPOP_YEARS[spec.variant]
    year = _clamp_year(spec.year, lo, hi)

    src_path = cache_dir / "_src" / f"worldpop_{spec.variant}_{iso3}_{year}.tif"
    clip_path = (
        cache_dir / f"worldpop_{spec.variant}_{iso3}_{year}_{bbox_key(bbox)}.tif"
    )
    if clip_path.exists() and not spec.force_refetch:
        return clip_path

    if not src_path.exists() or spec.force_refetch:
        url = worldpop_url(spec.variant, iso3, year)
        _download_to_cache(url, src_path, timeout_s=spec.timeout_s)
    _window_clip_to_4326(src_path, bbox, clip_path)
    return clip_path


def _fetch_ghsl(
    spec: PopulationFetchSpec,
    bbox: tuple[float, float, float, float],
    cache_dir: Path,
) -> Path:  # pragma: no cover - slice 3
    raise NotImplementedError(
        "GHSL population auto-fetch lands in a later slice; use provider "
        "'worldpop' or upload a GeoTIFF for now."
    )


def fetch_population_raster(
    spec: PopulationFetchSpec,
    bbox_4326: tuple[float, float, float, float],
    country_alpha2: str | None,
    cache_dir: Path,
) -> Path:
    """Resolve the population ``fetch`` spec to a local EPSG:4326 GeoTIFF clipped
    to ``bbox_4326``. Routes by provider; raises ``ValueError`` for a WorldPop
    fetch without a country code."""
    if spec.provider == "worldpop":
        if not country_alpha2:
            raise ValueError(
                "WorldPop population fetch requires the project country "
                "(ISO 3166-1 alpha-2) to select the per-country raster"
            )
        return _fetch_worldpop(
            spec, alpha2_to_alpha3(country_alpha2), bbox_4326, cache_dir
        )
    return _fetch_ghsl(spec, bbox_4326, cache_dir)


__all__ = [
    "PopulationFetchSpec",
    "alpha2_to_alpha3",
    "bbox_key",
    "fetch_population_raster",
    "nearest_ghsl_epoch",
    "worldpop_url",
]
