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
- **GHSL** — downloads the intersecting 10° R2023A tiles, skips documented ocean
  404s, mosaics them, and clips the result to the AOI.

Caching goes through the SAME leased Tier-1 artifact catalog as the OSM
extract (``get_or_build_cached_at``): the big WorldPop country download is one
artifact (keyed by provider+variant+iso3+year, reused across bbox changes) and
the AOI clip the loader reads is a second (keyed additionally by the bbox
hash); GHSL downloads its 10° tiles into the clip build's private staging and
discards them after the mosaic, so no bytes live outside the catalog's budget,
GC and integrity verification. ``single_flight`` still wraps each artifact for
in-process dedupe when no catalog is bound (tests, cache-disabled runs, whose
fallback is the plain filesystem primitive).

Pre-catalog note: bare ``worldpop_*.tif`` / ``ghsl_*`` files written by earlier
releases under the population cache dir are orphans — outside the budget, never
read again. Delete them once; the first apply after this change re-downloads
into the catalog.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from ghsci._hashing import tagged_digest
from ghsci.loaders._download import atomic_write, download_to_file, single_flight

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
    return tagged_digest("aoi_bbox", *(f"{c:.6f}" for c in bbox))[:12]


def worldpop_url(variant: WorldPopVariant, iso3: str, year: int) -> str:
    template = (
        _WORLDPOP_CONSTRAINED_URL
        if variant == "constrained"
        else _WORLDPOP_UNCONSTRAINED_URL
    )
    return template.format(year=year, iso3u=iso3.upper(), iso3l=iso3.lower())


# ---------------------------------------------------------------------------
# Raster I/O. (HTTP download lives in ``ghsci.loaders._download``.)
# ---------------------------------------------------------------------------


def _window_clip_to_4326(
    src_path: Path, bbox: tuple[float, float, float, float], out_path: Path
) -> None:
    """Window ``bbox`` (lon/lat) out of the local WGS84 raster ``src_path`` and
    write the clip to ``out_path`` as a GeoTIFF. Pads the window ~2 px and clamps
    it to the raster extent; raises ``ValueError`` if the AOI doesn't overlap."""
    import rasterio
    from rasterio.windows import Window, from_bounds

    def _write(part: Path) -> None:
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

    atomic_write(out_path, _write)


def _download_member(url: str, dest: Path, *, timeout_s: float) -> None:
    """`download_to_file` with its bool swallowed — a catalog `build` returns
    None, and a missing artifact here is an error, never a sparse-grid skip."""
    download_to_file(url, dest, timeout_s=timeout_s, label="population fetch")


def _fetch_worldpop(
    spec: PopulationFetchSpec,
    iso3: str,
    bbox: tuple[float, float, float, float],
    cache_dir: Path,
    *,
    cache_catalog_path: Path | None,
    cache_enabled: bool,
) -> Path:
    if spec.year is None:  # pragma: no cover - resolver always injects year
        raise ValueError("PopulationFetchSpec.year must be set before fetching")
    lo, hi = _WORLDPOP_YEARS[spec.variant]
    year = _clamp_year(spec.year, lo, hi)
    url = worldpop_url(spec.variant, iso3, year)

    from ghsci.loaders import _artifact_cache as ac

    # Two artifacts, deliberately: the ~90 MB country file is reused across
    # bbox changes (region iteration is the common case), while the small AOI
    # clip is keyed additionally by the bbox hash. single_flight gives the
    # prefetch thread and the loader in-process dedupe when no catalog is
    # bound; the catalog's lease covers every other case.
    src_name = f"worldpop_{spec.variant}_{iso3}_{year}.tif"
    src_key = ac.fingerprint("population_worldpop_src", spec.variant, iso3, year)
    with single_flight(src_key):
        src = ac.get_or_build_cached_at(
            cache_enabled=cache_enabled,
            cache_catalog_path=cache_catalog_path,
            landing_dir=cache_dir / "src" / src_key,
            members=[src_name],
            build=lambda staging: _download_member(
                url, staging / src_name, timeout_s=spec.timeout_s
            ),
            artifact_key=src_key,
            artifact_kind="population_source",
            producer="ghsci.loaders.population_fetch",
            producer_version="1",
            input_manifest={
                "provider": "worldpop",
                "variant": spec.variant,
                "iso3": iso3,
                "year": year,
                "url": url,
            },
            force=spec.force_refetch,
        )
    src_path = src.root_path / src_name

    clip_name = f"worldpop_{spec.variant}_{iso3}_{year}_{bbox_key(bbox)}.tif"
    clip_key = ac.fingerprint(
        "population_worldpop_clip", spec.variant, iso3, year, bbox_key(bbox)
    )
    with single_flight(clip_key):
        clip = ac.get_or_build_cached_at(
            cache_enabled=cache_enabled,
            cache_catalog_path=cache_catalog_path,
            landing_dir=cache_dir / "clip" / clip_key,
            members=[clip_name],
            build=lambda staging: _window_clip_to_4326(
                src_path, bbox, staging / clip_name
            ),
            artifact_key=clip_key,
            artifact_kind="population_clip",
            producer="ghsci.loaders.population_fetch",
            producer_version="1",
            input_manifest={
                "provider": "worldpop",
                "variant": spec.variant,
                "iso3": iso3,
                "year": year,
                "bbox_key": bbox_key(bbox),
                "source_artifact": src_key,
            },
            force=spec.force_refetch,
        )
    return clip.root_path / clip_name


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
    tile_dir: Path,
    timeout_s: float,
) -> Path | None:
    """Download + unzip one GHSL tile into ``tile_dir`` (the clip build's
    private staging); return the local .tif path, or ``None`` if the tile
    doesn't exist (ocean — sparse grid). Tiles are intermediates of the clip
    artifact and are discarded with the staging dir — keeping them around as
    bare files was exactly the unbudgeted-bytes hole this module had."""
    import zipfile

    src_dir = tile_dir
    tif = src_dir / f"ghsl_E{epoch}_R{row}_C{col}.tif"
    if tif.exists():
        return tif
    zip_path = src_dir / f"ghsl_E{epoch}_R{row}_C{col}.zip"
    if not zip_path.exists():
        ok = download_to_file(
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
            atomic_write(tif, lambda part: part.write_bytes(member.read()))
    return tif


def _mosaic_clip_to_4326(
    tif_paths: list[Path], bbox: tuple[float, float, float, float], out_path: Path
) -> None:
    """Mosaic ``tif_paths`` (already EPSG:4326) and clip to ``bbox``, writing a
    GeoTIFF to ``out_path``. Handles the single-tile case too."""
    import rasterio
    from rasterio.merge import merge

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

        def _write(part: Path) -> None:
            with rasterio.open(part, "w", **profile) as dst:
                dst.write(mosaic)

        atomic_write(out_path, _write)
    finally:
        for s in srcs:
            s.close()


def _fetch_ghsl(
    spec: PopulationFetchSpec,
    bbox: tuple[float, float, float, float],
    cache_dir: Path,
    *,
    cache_catalog_path: Path | None,
    cache_enabled: bool,
) -> Path:
    """GHSL GHS-POP 3ss WGS84: select the covering 10° tile(s), download + unzip
    them (skipping ocean tiles that 404), mosaic + clip to the AOI -> local
    EPSG:4326 GeoTIFF. One catalog artifact — the clip; the tiles are
    intermediates in its private staging and are discarded after the mosaic."""
    if spec.year is None:  # pragma: no cover - resolver always injects year
        raise ValueError("PopulationFetchSpec.year must be set before fetching")
    epoch = nearest_ghsl_epoch(spec.year)
    import shutil

    from ghsci.loaders import _artifact_cache as ac

    clip_name = f"ghsl_E{epoch}_{bbox_key(bbox)}.tif"
    clip_key = ac.fingerprint("population_ghsl_clip", epoch, bbox_key(bbox))

    def _build(staging: Path) -> None:
        tile_dir = staging / "_tiles"
        tile_dir.mkdir()
        tifs: list[Path] = []
        for row, col in ghsl_tiles_for_bbox(bbox):
            tif = _download_extract_ghsl_tile(epoch, row, col, tile_dir, spec.timeout_s)
            if tif is not None:
                tifs.append(tif)
        if not tifs:
            raise ValueError(
                f"GHSL GHS-POP epoch {epoch} has no land tiles covering the "
                f"project AOI {bbox} (the AOI may be entirely over ocean)."
            )
        _mosaic_clip_to_4326(tifs, bbox, staging / clip_name)
        # Intermediates must not ride into the published generation: catalog
        # accounting covers declared members only, so a stray tile would be
        # exactly the unaccounted disk this change removes.
        shutil.rmtree(tile_dir)

    with single_flight(clip_key):
        clip = ac.get_or_build_cached_at(
            cache_enabled=cache_enabled,
            cache_catalog_path=cache_catalog_path,
            landing_dir=cache_dir / "clip" / clip_key,
            members=[clip_name],
            build=_build,
            artifact_key=clip_key,
            artifact_kind="population_clip",
            producer="ghsci.loaders.population_fetch",
            producer_version="1",
            input_manifest={
                "provider": "ghsl",
                "epoch": epoch,
                "bbox_key": bbox_key(bbox),
                "tile_base": _GHSL_TILE_BASE,
            },
            force=spec.force_refetch,
        )
    return clip.root_path / clip_name


def fetch_population_raster(
    spec: PopulationFetchSpec,
    bbox_4326: tuple[float, float, float, float],
    country_alpha2: str | None,
    cache_dir: Path,
    *,
    cache_catalog_path: Path | None = None,
    cache_enabled: bool = True,
) -> Path:
    """Resolve the population ``fetch`` spec to a local EPSG:4326 GeoTIFF clipped
    to ``bbox_4326``. Routes by provider; raises ``ValueError`` for a WorldPop
    fetch without a country code. With a catalog bound the bytes land as leased,
    budgeted Tier-1 artifacts (see module docstring); without one the plain
    filesystem primitive keeps tests and cache-disabled runs working."""
    if spec.provider == "worldpop":
        if not country_alpha2:
            raise ValueError(
                "WorldPop population fetch requires the project country "
                "(ISO 3166-1 alpha-2) to select the per-country raster"
            )
        return _fetch_worldpop(
            spec,
            alpha2_to_alpha3(country_alpha2),
            bbox_4326,
            cache_dir,
            cache_catalog_path=cache_catalog_path,
            cache_enabled=cache_enabled,
        )
    return _fetch_ghsl(
        spec,
        bbox_4326,
        cache_dir,
        cache_catalog_path=cache_catalog_path,
        cache_enabled=cache_enabled,
    )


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
