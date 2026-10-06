"""Auto-fetch a population raster for an AOI from a remote service.

Used by ``RasterGridLoader.resolve_runtime_params`` (Mode B) when the population
source is configured with a ``fetch`` spec instead of an uploaded ``source_path``
— mirroring OsmLoader's Mode A / Mode B. Each provider downloads the data and
returns a local GeoTIFF clipped to the AOI in the product's own CRS, never
resampled — EPSG:4326 for WorldPop, ESRI:54009 for GHSL — so the loader reads it
exactly as it reads an upload.

Providers (verified June 2026):

- **WorldPop** — per-country 100 m GeoTIFFs, WGS84. The data server does NOT
  honour HTTP Range requests (a ``Range`` GET returns the full file), so a
  ``/vsicurl`` windowed read is impossible: we download the whole country file
  once (cached, shared across projects), then window the AOI locally. Variants:
  ``constrained`` → R2025A (latest, 2015-2030); ``unconstrained`` → the 2000-2020
  UN-adjusted product (R2025A has no unconstrained 100 m).
- **GHSL** — downloads the intersecting R2023A 100 m World Mollweide tiles (the
  product's native grid, which the Standard grid shares), skips documented ocean
  404s, mosaics them, and clips the result to the AOI.

Caching goes through the SAME leased Tier-1 artifact catalog as the OSM
extract (``get_or_build_cached_at``): the big WorldPop country download is one
artifact (keyed by provider+variant+iso3+year, reused across bbox changes) and
the AOI clip the loader reads is a second (keyed additionally by the bbox
hash); GHSL downloads its tiles into the clip build's private staging and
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

# GHSL GHS-POP R2023A at 100 m in World Mollweide: the product's native grid
# (JRC warps its 3 arc-second WGS84 tiles from it) and the grid the canonical g1
# lattice was built on (ADR 0002), so a clip of these tiles is an exact sub-grid
# of the Standard grid. Each tile is a 1,000 km square (10,000 x 10,000 px),
# ZIP-wrapped, on a fixed global grid. Anchors verified against the live FTP
# (R6_C17 bounds = [-2,041,000, 3,000,000, -1,041,000, 4,000,000]): the grid's NW
# corner is (-18,041,000, 9,000,000). The directory uses ``V1-0`` (hyphen) and the
# filename ``V1_0`` (underscore). The grid is sparse — ocean tiles 404, which the
# fetch skips.
_GHSL_TILE_BASE = (
    "https://jeodpp.jrc.ec.europa.eu/ftp/jrc-opendata/GHSL/GHS_POP_GLOBE_R2023A/"
    "GHS_POP_E{epoch}_GLOBE_R2023A_54009_100/V1-0/tiles/"
    "GHS_POP_E{epoch}_GLOBE_R2023A_54009_100_V1_0_R{row}_C{col}.zip"
)
_GHSL_CRS = "ESRI:54009"
_GHSL_PIXEL_M = 100.0
_GHSL_TILE_M = 1_000_000.0
_GHSL_GRID_X0 = -18_041_000.0  # west edge of column 1
_GHSL_GRID_Y0 = 9_000_000.0  # north edge of row 1

# What each provider's fetch returns, as a revision. Bump it when the SAME request
# starts returning DIFFERENT DATA (another product, grid, clip rule or coverage), so
# a project built on the old data shows as out of date instead of "current".
# Revision 1 is every provider's original behaviour and is never part of a project's
# freshness fingerprint, so only providers that moved are flagged.
#   ghsl 2: the native 100 m World Mollweide tiles replaced the 3 arc-second WGS84 ones.
_FETCH_REVISION: dict[str, int] = {"ghsl": 2, "worldpop": 1}


def fetch_revision(provider: str | None) -> int:
    """The revision of ``provider``'s fetch; 1 for a provider that never moved or an
    unknown one."""
    return _FETCH_REVISION.get(provider or "", 1)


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


def pad_bbox(
    bbox: tuple[float, float, float, float], margin_m: float
) -> tuple[float, float, float, float]:
    """``bbox`` (lon/lat) grown by at least ``margin_m`` metres on every side.

    The degrees are sized at the bbox's most poleward edge for longitude and at the
    equator for latitude, where a degree is shortest, so the margin is never short;
    it over-pads slightly instead. Clamped to the globe."""
    import math

    if margin_m <= 0:
        return bbox
    min_lon, min_lat, max_lon, max_lat = bbox
    # Slightly under the true shortest metres per degree (110,574 m of latitude and
    # 111,319 m of longitude, both at the equator), so the margin errs long.
    d_lat = margin_m / 110_570.0
    poleward = min(89.0, max(abs(min_lat), abs(max_lat)) + d_lat)
    d_lon = margin_m / (111_300.0 * math.cos(math.radians(poleward)))
    return (
        max(-180.0, min_lon - d_lon),
        max(-90.0, min_lat - d_lat),
        min(180.0, max_lon + d_lon),
        min(90.0, max_lat + d_lat),
    )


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


def ghsl_bounds(
    bbox: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    """``bbox`` (lon/lat) in ESRI:54009, snapped outward to whole 100 m pixels.

    Mollweide bends meridians and parallels, so the corners alone are not the
    extent: pyproj densifies the edges first. The grid's origin is a multiple of
    100 m, so snapping to multiples of 100 m lands on its pixel edges."""
    import math

    from pyproj import Transformer

    to_grid = Transformer.from_crs("EPSG:4326", _GHSL_CRS, always_xy=True)
    min_x, min_y, max_x, max_y = to_grid.transform_bounds(*bbox, densify_pts=21)
    px = _GHSL_PIXEL_M
    return (
        math.floor(min_x / px) * px,
        math.floor(min_y / px) * px,
        math.ceil(max_x / px) * px,
        math.ceil(max_y / px) * px,
    )


def ghsl_tiles_for_bbox(
    bbox: tuple[float, float, float, float],
) -> list[tuple[int, int]]:
    """The ``(row, col)`` GHSL tile indices covering ``bbox`` (lon/lat). Rows
    increase southward."""
    import math

    min_x, min_y, max_x, max_y = ghsl_bounds(bbox)

    def _col(x: float) -> int:
        return int(math.floor((x - _GHSL_GRID_X0) / _GHSL_TILE_M)) + 1

    def _row(y: float) -> int:
        return int(math.floor((_GHSL_GRID_Y0 - y) / _GHSL_TILE_M)) + 1

    # Index the outermost PIXEL CENTRES, not the edges: a snapped edge can sit
    # exactly on a tile boundary, and the tile beyond it holds none of the AOI.
    half = _GHSL_PIXEL_M / 2
    cols = range(_col(min_x + half), _col(max_x - half) + 1)
    rows = range(_row(max_y - half), _row(min_y + half) + 1)  # north -> south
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


def _mosaic_clip(
    tif_paths: list[Path], bounds: tuple[float, float, float, float], out_path: Path
) -> None:
    """Mosaic ``tif_paths`` (tiles of one pixel grid) and clip to ``bounds`` (their
    CRS, snapped to that grid), writing a GeoTIFF to ``out_path``. Every output
    pixel is a source pixel, copied — no resampling. Handles one tile too."""
    import rasterio
    from rasterio.merge import merge

    srcs = [rasterio.open(p) for p in tif_paths]
    try:
        # ``bounds`` clips the mosaic to the AOI as it merges.
        mosaic, transform = merge(srcs, bounds=bounds)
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
    """GHSL GHS-POP 100 m World Mollweide: select the covering tile(s), download
    + unzip them (skipping ocean tiles that 404), mosaic + clip to the AOI ->
    local ESRI:54009 GeoTIFF. One catalog artifact — the clip; the tiles are
    intermediates in its private staging and are discarded after the mosaic."""
    if spec.year is None:  # pragma: no cover - resolver always injects year
        raise ValueError("PopulationFetchSpec.year must be set before fetching")
    epoch = nearest_ghsl_epoch(spec.year)
    import shutil

    from ghsci.loaders import _artifact_cache as ac

    clip_name = f"ghsl_E{epoch}_54009_100_{bbox_key(bbox)}.tif"
    clip_key = ac.fingerprint("population_ghsl_54009_100_clip", epoch, bbox_key(bbox))
    bounds = ghsl_bounds(bbox)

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
        _mosaic_clip(tifs, bounds, staging / clip_name)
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
    """Resolve the population ``fetch`` spec to a local GeoTIFF clipped to
    ``bbox_4326``, in the product's own CRS (see the module docstring). Routes by
    provider; raises ``ValueError`` for a WorldPop fetch without a country code.
    With a catalog bound the bytes land as leased,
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
    "fetch_revision",
    "ghsl_bounds",
    "pad_bbox",
    "ghsl_tile_url",
    "ghsl_tiles_for_bbox",
    "nearest_ghsl_epoch",
    "worldpop_url",
]
