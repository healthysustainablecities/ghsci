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
from typing import Any, Literal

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

# GHSL GHS-POP R2023A, 3 arc-second WGS84 tiles (~90 m). Each tile is a
# 10°x10° ZIP-wrapped GeoTIFF on a fixed global grid. Anchors verified against
# the live FTP (R7_C17 bounds = [-20.01, 19.1, -10.01, 29.1]): the grid's NW
# corner is (lon -180.01, lat 89.1). The directory uses ``V1-0`` (hyphen) and the
# filename ``V1_0`` (underscore). The grid is sparse — ocean tiles 404, which the
# fetch skips.
_GHSL_TILE_BASE = (
    "https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/GHS_POP_GLOBE_R2023A/"
    "GHS_POP_E{epoch}_GLOBE_R2023A_4326_3ss/V1-0/tiles/"
    "GHS_POP_E{epoch}_GLOBE_R2023A_4326_3ss_V1_0_R{row}_C{col}.zip"
)
_GHSL_TILE_DEG = 10.0
_GHSL_GRID_LON0 = -180.01  # west edge of column 1
_GHSL_GRID_LAT0 = 89.1  # north edge of row 1

# GHSL GHS-POP R2023A published epochs (5-year; 2025/2030 are projection
# products). Used by the GHSL fetch.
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


def _download_to_cache(
    url: str,
    dest: Path,
    *,
    timeout_s: float,
    allow_missing: bool = False,
    transport: Any = None,
) -> bool:
    """Stream ``url`` to ``dest``. Writes to a ``.part`` temp then atomically
    renames, so a concurrent apply never sees a truncated file. Returns ``True``
    on success. With ``allow_missing`` a 404 returns ``False`` (used for the
    sparse GHSL tile grid, where ocean tiles legitimately 404); otherwise a
    non-200 raises ``RuntimeError`` with the URL.

    ``transport`` is an injection seam for tests (an ``httpx.MockTransport``);
    production passes ``None`` and gets an ``httpx.HTTPTransport(retries=3)``."""
    import httpx

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + f".part-{id(url):x}")
    # Separate connect timeout: a dead/unreachable host should fail in
    # seconds, while reads stay generous (``timeout_s``) for the large
    # country/tile payloads (~90 MB for a WorldPop per-country file).
    timeout = httpx.Timeout(timeout_s, connect=30.0)
    # Retry only connection-establishment failures (transient DNS / TCP reset
    # on a long ~90 MB transfer). HTTPTransport(retries=) does NOT retry
    # mid-body read failures or 5xx — the ``.part`` temp + atomic rename
    # already guard against partial bodies, and silently re-pulling on a 5xx
    # could mask a real upstream outage. follow_redirects + timeout live on the
    # Client (WorldPop / GHSL 30x to the actual file).
    if transport is None:
        transport = httpx.HTTPTransport(retries=3)
    try:
        with (
            httpx.Client(
                transport=transport, follow_redirects=True, timeout=timeout
            ) as client,
            client.stream("GET", url) as response,
        ):
            if response.status_code == 404 and allow_missing:
                return False
            if response.status_code != 200:
                raise RuntimeError(
                    f"population fetch failed: HTTP {response.status_code} for {url}"
                )
            with part.open("wb") as fh:
                for chunk in response.iter_bytes(_DOWNLOAD_CHUNK):
                    fh.write(chunk)
        part.replace(dest)
        return True
    finally:
        part.unlink(missing_ok=True)


def _window_clip_to_4326(
    src_path: Path, bbox: tuple[float, float, float, float], out_path: Path
) -> None:
    """Window ``bbox`` (lon/lat) out of the local WGS84 raster ``src_path`` and
    write the clip to ``out_path`` as a GeoTIFF. Pads the window ~2 px and clamps
    it to the raster extent; raises ``ValueError`` if the AOI doesn't overlap."""
    import rasterio
    from rasterio.windows import Window, from_bounds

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


def ghsl_tiles_for_bbox(
    bbox: tuple[float, float, float, float],
) -> list[tuple[int, int]]:
    """The ``(row, col)`` GHSL 3ss tile indices whose 10°x10° cells cover
    ``bbox`` (lon/lat). Rows increase southward."""
    import math

    min_lon, min_lat, max_lon, max_lat = bbox

    def _col(lon: float) -> int:
        return int(math.floor((lon - _GHSL_GRID_LON0) / _GHSL_TILE_DEG)) + 1

    def _row(lat: float) -> int:
        return int(math.floor((_GHSL_GRID_LAT0 - lat) / _GHSL_TILE_DEG)) + 1

    cols = range(_col(min_lon), _col(max_lon) + 1)
    rows = range(_row(max_lat), _row(min_lat) + 1)  # north (small) -> south (large)
    return [(r, c) for r in rows for c in cols]


def ghsl_tile_url(epoch: int, row: int, col: int) -> str:
    return _GHSL_TILE_BASE.format(epoch=epoch, row=row, col=col)


def _download_extract_ghsl_tile(
    epoch: int,
    row: int,
    col: int,
    cache_dir: Path,
    timeout_s: float,
    *,
    force_refetch: bool = False,
) -> Path | None:
    """Download + unzip one GHSL tile into the cache; return the local .tif path,
    or ``None`` if the tile doesn't exist (ocean — sparse grid). With
    ``force_refetch`` both the cached tif and the cached zip are bypassed and
    re-downloaded (mirrors the WorldPop ``_src`` guard)."""
    import zipfile

    src_dir = cache_dir / "_src"
    tif = src_dir / f"ghsl_E{epoch}_R{row}_C{col}.tif"
    if tif.exists() and not force_refetch:
        return tif
    zip_path = src_dir / f"ghsl_E{epoch}_R{row}_C{col}.zip"
    if not zip_path.exists() or force_refetch:
        ok = _download_to_cache(
            ghsl_tile_url(epoch, row, col),
            zip_path,
            timeout_s=timeout_s,
            allow_missing=True,
        )
        if not ok:
            return None
    with zipfile.ZipFile(zip_path) as zf:
        members = [n for n in zf.namelist() if n.lower().endswith(".tif")]
        if not members:
            raise RuntimeError(f"GHSL tile {zip_path.name} contains no GeoTIFF")
        with zf.open(members[0]) as member:
            part = tif.with_suffix(f".part-{id(member):x}")
            try:
                with part.open("wb") as fh:
                    fh.write(member.read())
                part.replace(tif)
            finally:
                part.unlink(missing_ok=True)
    return tif


def _mosaic_clip_to_4326(
    tif_paths: list[Path], bbox: tuple[float, float, float, float], out_path: Path
) -> None:
    """Mosaic ``tif_paths`` (already EPSG:4326) and clip to ``bbox``, writing a
    GeoTIFF to ``out_path``. Handles the single-tile case too."""
    import rasterio
    from rasterio.merge import merge

    out_path.parent.mkdir(parents=True, exist_ok=True)
    part = out_path.with_suffix(out_path.suffix + f".part-{id(out_path):x}")
    srcs = [rasterio.open(p) for p in tif_paths]
    try:
        # ``bounds`` clips the mosaic to the AOI as it merges.
        mosaic, transform = merge(srcs, bounds=bbox)
        profile = srcs[0].profile.copy()
        profile.update(
            height=mosaic.shape[1],
            width=mosaic.shape[2],
            transform=transform,
            count=mosaic.shape[0],
            driver="GTiff",
            compress="deflate",
        )
        with rasterio.open(part, "w", **profile) as dst:
            dst.write(mosaic)
        part.replace(out_path)
    finally:
        for s in srcs:
            s.close()
        part.unlink(missing_ok=True)


def _fetch_ghsl(
    spec: PopulationFetchSpec,
    bbox: tuple[float, float, float, float],
    cache_dir: Path,
) -> Path:
    """GHSL GHS-POP 3ss WGS84: select the covering 10° tile(s), download + unzip
    them (skipping ocean tiles that 404), mosaic + clip to the AOI -> local
    EPSG:4326 GeoTIFF."""
    if spec.year is None:  # pragma: no cover - resolver always injects year
        raise ValueError("PopulationFetchSpec.year must be set before fetching")
    epoch = nearest_ghsl_epoch(spec.year)
    clip_path = cache_dir / f"ghsl_E{epoch}_{bbox_key(bbox)}.tif"
    if clip_path.exists() and not spec.force_refetch:
        return clip_path

    tifs: list[Path] = []
    for row, col in ghsl_tiles_for_bbox(bbox):
        tif = _download_extract_ghsl_tile(
            epoch,
            row,
            col,
            cache_dir,
            spec.timeout_s,
            force_refetch=spec.force_refetch,
        )
        if tif is not None:
            tifs.append(tif)
    if not tifs:
        raise ValueError(
            f"GHSL GHS-POP epoch {epoch} has no land tiles covering the project "
            f"AOI {bbox} (the AOI may be entirely over ocean)."
        )
    _mosaic_clip_to_4326(tifs, bbox, clip_path)
    return clip_path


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
    "ghsl_tile_url",
    "ghsl_tiles_for_bbox",
    "nearest_ghsl_epoch",
    "worldpop_url",
]
