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
  product's native grid, which the canonical grid shares), asking only for the tiles
  of the bundled land index (ocean slots do not exist, and a 404 on a land tile is an
  error), mosaics them, and clips the result to the AOI.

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

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from ghsci._abort import raise_if_aborted
from ghsci._geotiff import require_whole_geotiff
from ghsci._hashing import sha256_file, tagged_digest
from ghsci.loaders._download import (
    DownloadHTTPError,
    atomic_write,
    download_to_file,
    single_flight,
)
from ghsci.loaders.pins import SourcePinUnavailable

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
# of the canonical grid. Each tile is a 1,000 km square (10,000 x 10,000 px),
# ZIP-wrapped, on a fixed global grid, except the last column (C36), which is 1,082
# km (10,820 px) wide and ends at x = 18,041,000. Anchors verified against the live FTP
# (R6_C17 bounds = [-2,041,000, 3,000,000, -1,041,000, 4,000,000]): the grid's NW
# corner is (-18,041,000, 9,000,000). The directory uses ``V1-0`` (hyphen) and the
# filename ``V1_0`` (underscore). The grid is sparse: ocean slots do not exist
# (see ``_GHSL_LAND_TILES``) and are never requested.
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
_GHSL_ORIGIN = (_GHSL_GRID_X0, _GHSL_GRID_Y0)
#: The product's longer side: 36 columns, the last 1,082 km wide.
_GHSL_SIZE_PX = 360_820

# The tiles that EXIST: 375 of the 18 x 36 = 648 slots, one bit per column (bit 0 =
# C1) per row (R1 first). The rest are ocean and 404. Probed on the live server on
# 2026-10-06 for epochs 1975, 2025 and 2030 (identical; the product is a fixed R2023A
# V1-0 grid). With the index a 404 on a tile that should exist is an error rather than
# a silent "ocean", which would turn a missing quadrant into zero people, cached.
# To regenerate: HEAD ``ghsl_tile_url(epoch, row, col)`` for every slot.
_GHSL_LAND_TILES: tuple[int, ...] = (
    0x001FFF000,  # R1
    0x03FFFFF80,  # R2
    0x0FFFEFFF0,  # R3
    0x07FFE3F80,  # R4
    0x07FFF9F80,  # R5
    0x0FFFF1786,  # R6
    0x5FFFF9FCE,  # R7
    0xFFEFF9F80,  # R8
    0xFFEFFBF07,  # R9
    0xFFAFD7F15,  # R10
    0xFF8FA7C1F,  # R11
    0xFF1F8FC3F,  # R12
    0x3F0783DF2,  # R13
    0x3F11B3C00,  # R14
    0x1C0E03808,  # R15
    0x06085F000,  # R16
    0x00FFEE100,  # R17
    0x003FFF800,  # R18
)

# An automatic download fetches at most this many tiles (each a 1,000 km square, tens
# of MB zipped); more is a region far beyond what the analysis can use (the lattice
# itself stops at 500,000 cells) and would allocate the whole mosaic in memory.
_MAX_GHSL_TILES = 9


def ghsl_tile_exists(row: int, col: int) -> bool:
    """Whether the R{row}_C{col} slot of the GHS-POP grid holds data (land)."""
    return 1 <= row <= len(_GHSL_LAND_TILES) and bool(
        _GHSL_LAND_TILES[row - 1] >> (col - 1) & 1 if 1 <= col <= 36 else 0
    )


# What each provider's fetch returns, as a revision. Bump it when the SAME request
# starts returning DIFFERENT DATA (another product, grid, clip rule or coverage), so
# a project built on the old data shows as out of date instead of "current".
# Revision 1 is every provider's original behaviour and is never part of a project's
# freshness fingerprint, so only providers that moved are flagged.
#   ghsl 2: the native 100 m World Mollweide tiles replaced the 3 arc-second WGS84 ones.
#   worldpop 2: the clip covers every cell that touches the region and mosaics the
#     neighbouring countries' rasters, so every WorldPop project's data can differ.
#   worldpop 3: a neighbour WorldPop publishes no raster for is left out instead of
#     failing the fetch; the clip reaches past a national raster's edge as NoData
#     instead of stopping at it; and NoData buffer cells now read as unpopulated.
#   ghsl 3, worldpop 4: the clip names the product it was cut from (its size and
#     corner), so a reader can read it on the product's own pyramid.
_FETCH_REVISION: dict[str, int] = {"ghsl": 3, "worldpop": 4}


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

    # Kosovo has no ISO 3166-1 code; XK / XKX is the user-assigned one WorldPop uses.
    if alpha2.upper() == "XK":
        return "XKX"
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


# The certified dataset a fetch returns, per product. The fetch picks the product
# (WorldPop's "unconstrained" is a different release, not a variant of R2025A), so the
# dataset a run is certified and cited as follows the fetch, not the preset.
_FETCH_DATASET_IDS = {
    ("ghsl", None): "ghsl_ghs_pop_r2023a",
    ("worldpop", "constrained"): "worldpop_r2025a",
    ("worldpop", "unconstrained"): "worldpop_unadj_2000_2020",
}
_WORLDPOP_RELEASE = {
    "constrained": "R2025A (2015-2030)",
    "unconstrained": "2000-2020 UN-adjusted",
}
# GHS-POP R2023A: the epochs after the last observation (2020) are projections.
_GHSL_FIRST_PROJECTION_EPOCH = 2025


def resolve_fetch_product(spec: PopulationFetchSpec) -> dict[str, Any]:
    """What a fetch request resolves to, without touching the network.

    The request carries the project's target year; the data carries the year of the
    product it actually is (a GHSL epoch, or a WorldPop year clamped into the range
    the variant publishes). Provenance records the second, and the loader identity
    follows it: requests that resolve to the same product are the same input.

    Raises ``ValueError`` for a request without a year (the resolver always injects it).
    """
    if spec.year is None:
        raise ValueError("PopulationFetchSpec.year must be set before fetching")
    if spec.provider == "ghsl":
        year = nearest_ghsl_epoch(spec.year)
        return {
            "provider": "ghsl",
            "variant": None,
            "year": year,
            "release": "R2023A",
            "dataset_id": _FETCH_DATASET_IDS[("ghsl", None)],
            "projection": year >= _GHSL_FIRST_PROJECTION_EPOCH,
        }
    lo, hi = _WORLDPOP_YEARS[spec.variant]
    return {
        "provider": "worldpop",
        "variant": spec.variant,
        "year": _clamp_year(spec.year, lo, hi),
        "release": _WORLDPOP_RELEASE[spec.variant],
        "dataset_id": _FETCH_DATASET_IDS[("worldpop", spec.variant)],
        # Not stated by the publisher in any machine-readable form (unlike GHSL's
        # 2025 and 2030): unknown, not "no".
        "projection": None,
    }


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


def _padded_window(src: Any, bbox: tuple[float, float, float, float]) -> Any | None:
    """The window of ``src`` holding ``bbox`` (lon/lat): every pixel it touches, rounded
    outward, plus one more on each side; ``None`` when they do not overlap.

    NOT clamped to the raster. A national file is cropped tight to its own country, so
    a region on its coast or border reaches past the file's edge; that ground is outside
    the country, which the file says nothing about, and is read as NoData (a boundless
    read) rather than cut off. Cut off, the cells there hung off the clip and the run
    failed ("extends beyond the source raster's extent")."""
    import math

    from rasterio.windows import Window, from_bounds

    window = from_bounds(*bbox, transform=src.transform)
    col0 = math.floor(window.col_off) - 1
    row0 = math.floor(window.row_off) - 1
    col1 = math.ceil(window.col_off + window.width) + 1
    row1 = math.ceil(window.row_off + window.height) + 1
    if min(col1, src.width) <= max(col0, 0) or min(row1, src.height) <= max(row0, 0):
        return None
    return Window(col0, row0, col1 - col0, row1 - row0)


def _valid(data: Any, nodata: float | None) -> Any:
    import numpy as np

    return np.isfinite(data) & (True if nodata is None else data != nodata)


# How far (in pixels) a country's raster may sit off the first one's grid before they
# stop being one lattice. The national files carry rounding of 3 arc-seconds at the
# 1e-3 pixel level; a half pixel is a different grid, and mosaicking it would resample.
_LATTICE_TOLERANCE_PX = 0.01


def _mosaic_windows(parts: list[tuple[Any, Any, float | None]]) -> tuple[Any, Any]:
    """Copy ``(data, transform, nodata)`` windows onto the FIRST one's pixel grid,
    wherever it has no data yet. Nothing is resampled: every output pixel is a source
    pixel, so the windows must sit on one lattice, and a source that does not is an
    error. Each window's own NoData marks its own gaps (national files need not agree);
    the clip is written with the first one's.

    The national rasters are cut from one global grid and are NoData outside their own
    border, so wherever two windows overlap at most one holds a value."""
    import math

    import numpy as np
    from rasterio.transform import Affine

    first_transform, nodata = parts[0][1], parts[0][2]
    px, py = first_transform.a, first_transform.e
    placed: list[tuple[Any, int, int, float | None]] = []
    for data, transform, own_nodata in parts:
        if not (
            math.isclose(transform.a, px, rel_tol=1e-6)
            and math.isclose(transform.e, py, rel_tol=1e-6)
        ):
            raise ValueError(
                "the national population rasters have different pixel sizes "
                f"({transform.a} vs {px}); they cannot be mosaicked without resampling"
            )
        col = (transform.c - first_transform.c) / px
        row = (transform.f - first_transform.f) / py
        if (
            abs(col - round(col)) > _LATTICE_TOLERANCE_PX
            or abs(row - round(row)) > _LATTICE_TOLERANCE_PX
        ):
            raise ValueError(
                "the national population rasters are not on one pixel grid (offset "
                f"{col:.3f} x {row:.3f} px); they cannot be mosaicked without resampling"
            )
        placed.append((data, round(row), round(col), own_nodata))

    min_row = min(r for _, r, _, _ in placed)
    min_col = min(c for _, _, c, _ in placed)
    max_row = max(r + d.shape[1] for d, r, _, _ in placed)
    max_col = max(c + d.shape[2] for d, _, c, _ in placed)
    bands = placed[0][0].shape[0]
    fill = np.nan if nodata is None else nodata
    canvas = np.full(
        (bands, max_row - min_row, max_col - min_col), fill, dtype=placed[0][0].dtype
    )
    for data, row, col, own_nodata in placed:
        view = canvas[
            :,
            row - min_row : row - min_row + data.shape[1],
            col - min_col : col - min_col + data.shape[2],
        ]
        take = _valid(data, own_nodata) & ~_valid(view, nodata)
        view[take] = data[take]
    return canvas, first_transform @ Affine.translation(min_col, min_row)


def _window_clip_to_4326(
    src_paths: Sequence[Path], bbox: tuple[float, float, float, float], out_path: Path
) -> None:
    """Window ``bbox`` (lon/lat) out of the local WGS84 raster(s) ``src_paths`` and
    write the clip to ``out_path`` as a GeoTIFF. One raster: its window, as is. Several
    (a region that reaches a border needs each country's): the windows are mosaicked
    onto one grid without resampling (:func:`_mosaic_windows`). A raster that does not
    reach the AOI is left out; raises ``ValueError`` if none does."""
    import rasterio

    from ghsci.imagery.ee_emulation import product_tags

    def _write(part: Path) -> None:
        parts: list[tuple[Any, Any, float | None]] = []
        profile: dict[str, Any] = {}
        tags: dict[str, str] = {}
        for src_path in src_paths:
            with rasterio.open(src_path) as src:
                window = _padded_window(src, bbox)
                if window is None:
                    continue
                if not parts:
                    profile = src.profile.copy()
                    # ponytail: a mosaic of countries names the first; Earth Engine
                    # holds one image per country, so a border cell may differ.
                    tags = product_tags(
                        max(src.width, src.height), (src.transform.c, src.transform.f)
                    )
                fill = float("nan") if src.nodata is None else src.nodata
                parts.append(
                    (
                        src.read(window=window, boundless=True, fill_value=fill),
                        src.window_transform(window),
                        src.nodata,
                    )
                )
        if not parts:
            names = ", ".join(path.name for path in src_paths)
            raise ValueError(
                f"population raster(s) {names} do not overlap the project AOI {bbox}"
            )
        data, transform = parts[0][:2] if len(parts) == 1 else _mosaic_windows(parts)
        profile.update(
            height=int(data.shape[1]),
            width=int(data.shape[2]),
            transform=transform,
            driver="GTiff",
            compress="deflate",
        )
        with rasterio.open(part, "w", **profile) as dst:
            dst.write(data)
            dst.update_tags(**tags)
        require_whole_geotiff(part)

    atomic_write(out_path, _write)


def _download_member(url: str, dest: Path, *, timeout_s: float) -> None:
    """`download_to_file` as a catalog `build` body: a missing artifact is an error."""
    download_to_file(url, dest, timeout_s=timeout_s, label="population fetch")


def _download_worldpop_member(url: str, dest: Path, *, timeout_s: float) -> None:
    """Download a WorldPop national file and prove it is the raster before it can be
    catalogued. A 200 is not proof: a maintenance or redirect page would be stored
    as the ``.tif``, every later clip would fail on it, and it would stay a cache hit
    until someone forced a refresh."""
    import rasterio
    from rasterio.errors import RasterioError

    _download_member(url, dest, timeout_s=timeout_s)
    try:
        with rasterio.open(dest) as src:
            usable = (
                src.count >= 1
                and src.width > 0
                and src.height > 0
                and src.crs is not None
                and src.crs.to_epsg() == 4326
            )
    except RasterioError as exc:
        raise ValueError(
            f"{url} did not download as a GeoTIFF ({exc}); the server may be returning "
            "an error page. Try again later."
        ) from exc
    if not usable:
        raise ValueError(
            f"{url} downloaded, but is not a non-empty WGS84 (EPSG:4326) GeoTIFF."
        )


def _source_builder(url: str, name: str, timeout_s: float) -> Callable[[Path], None]:
    """The catalog ``build`` body for one national file (bound per country: a closure
    over a loop variable would build every file from the last URL)."""

    def build(staging: Path) -> None:
        _download_worldpop_member(url, staging / name, timeout_s=timeout_s)

    return build


def worldpop_countries(
    country_alpha2: str | None, also_alpha3: Sequence[str] = ()
) -> list[str]:
    """The ISO alpha-3 codes of the national rasters a WorldPop fetch needs: the
    project's own country first, then the others its region reaches. Raises
    ``ValueError`` when there is neither."""
    codes = [alpha2_to_alpha3(country_alpha2)] if country_alpha2 else []
    codes.extend(code for code in also_alpha3 if code not in codes)
    if not codes:
        raise ValueError(
            "WorldPop population fetch requires the project country "
            "(ISO 3166-1 alpha-2) to select the per-country raster"
        )
    return codes


def _fetch_worldpop(
    spec: PopulationFetchSpec,
    iso3s: Sequence[str],
    bbox: tuple[float, float, float, float],
    cache_dir: Path,
    *,
    cache_catalog_path: Path | None,
    cache_enabled: bool,
    report: dict[str, Any] | None = None,
    expected_sha256: str | None = None,
) -> Path:
    """Download the national rasters ``iso3s`` (the project's own country first) and
    clip the region out of them. WorldPop does not publish every product for every
    code (no 100 m raster for the Vatican, which every Rome region reaches; no
    UN-adjusted 2000-2020 file for Kosovo or Jersey): a NEIGHBOUR without one is left
    out, its ground reading as NoData, and named in ``report``; the project's own
    country without one is an error. ``report`` receives ``countries`` (the rasters
    actually read) and ``countries_without_product``."""
    year = int(resolve_fetch_product(spec)["year"])

    from ghsci.loaders import _artifact_cache as ac

    # Two kinds of artifact, deliberately: each ~90 MB country file is reused across
    # bbox changes (region iteration is the common case), while the small AOI clip
    # is keyed additionally by the bbox hash and the countries it mosaics.
    # single_flight gives the prefetch thread and the loader in-process dedupe when
    # no catalog is bound; the catalog's lease covers every other case.
    src_paths: list[Path] = []
    src_keys: list[str] = []
    used: list[str] = []
    missing: list[str] = []
    for position, iso3 in enumerate(iso3s):
        url = worldpop_url(spec.variant, iso3, year)
        src_name = f"worldpop_{spec.variant}_{iso3}_{year}.tif"
        src_key = ac.fingerprint("population_worldpop_src", spec.variant, iso3, year)
        try:
            src = _worldpop_source(
                ac,
                spec,
                url=url,
                src_name=src_name,
                src_key=src_key,
                iso3=iso3,
                year=year,
                cache_dir=cache_dir,
                cache_catalog_path=cache_catalog_path,
                cache_enabled=cache_enabled,
            )
        except DownloadHTTPError as exc:
            if exc.status_code != 404:
                raise
            if position == 0:
                raise ValueError(
                    f"WorldPop publishes no {spec.variant} {year} raster for {iso3} "
                    f"({url} does not exist). Choose the other WorldPop variant, or GHSL."
                ) from exc
            missing.append(iso3)
            continue
        src_paths.append(src.root_path / src_name)
        src_keys.append(src_key)
        used.append(iso3)

    if report is not None:
        report["countries"] = list(used)
        report["countries_without_product"] = missing
    countries = "-".join(used)
    clip_name = f"worldpop_{spec.variant}_{countries}_{year}_{bbox_key(bbox)}.tif"
    clip_key = ac.fingerprint(
        "population_worldpop_clip",
        spec.variant,
        countries,
        year,
        bbox_key(bbox),
        fetch_revision("worldpop"),
    )
    with single_flight(clip_key):
        clip = ac.get_or_build_cached_at(
            cache_enabled=cache_enabled,
            cache_catalog_path=cache_catalog_path,
            landing_dir=cache_dir / "clip" / clip_key,
            members=[clip_name],
            build=_held_to_pin(
                lambda staging: _window_clip_to_4326(
                    src_paths, bbox, staging / clip_name
                ),
                clip_name,
                expected_sha256,
            ),
            artifact_key=clip_key,
            artifact_kind="population_clip",
            producer="ghsci.loaders.population_fetch",
            producer_version="1",
            input_manifest={
                "provider": "worldpop",
                "variant": spec.variant,
                "countries": list(used),
                "year": year,
                "bbox_key": bbox_key(bbox),
                "source_artifacts": src_keys,
                "fetch_revision": fetch_revision("worldpop"),
            },
            force=spec.force_refetch,
        )
    return clip.root_path / clip_name


def _worldpop_source(
    ac: Any,
    spec: PopulationFetchSpec,
    *,
    url: str,
    src_name: str,
    src_key: str,
    iso3: str,
    year: int,
    cache_dir: Path,
    cache_catalog_path: Path | None,
    cache_enabled: bool,
) -> Any:
    """One national file as a cached artifact (downloaded once, reused across bbox
    changes). Raises ``DownloadHTTPError`` when the server has no such file."""
    with single_flight(src_key):
        return ac.get_or_build_cached_at(
            cache_enabled=cache_enabled,
            cache_catalog_path=cache_catalog_path,
            landing_dir=cache_dir / "src" / src_key,
            members=[src_name],
            build=_source_builder(url, src_name, spec.timeout_s),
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
    """The ``(row, col)`` GHSL tiles holding data under ``bbox`` (lon/lat). Rows
    increase southward. Ocean slots are left out: they do not exist."""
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
    return [(r, c) for r in rows for c in cols if ghsl_tile_exists(r, c)]


def ghsl_tile_url(epoch: int, row: int, col: int) -> str:
    return _GHSL_TILE_BASE.format(epoch=epoch, row=row, col=col)


def _download_extract_ghsl_tile(
    epoch: int,
    row: int,
    col: int,
    tile_dir: Path,
    timeout_s: float,
) -> Path:
    """Download + unzip one GHSL tile into ``tile_dir`` (the clip build's
    private staging) and return the local .tif path. The caller asks only for
    tiles that exist (``ghsl_tile_exists``), so a 404 is an error. Tiles are
    intermediates of the clip artifact and are discarded with the staging dir —
    keeping them around as bare files was exactly the unbudgeted-bytes hole this
    module had."""
    import zipfile

    src_dir = tile_dir
    tif = src_dir / f"ghsl_E{epoch}_R{row}_C{col}.tif"
    if tif.exists():
        return tif
    zip_path = src_dir / f"ghsl_E{epoch}_R{row}_C{col}.zip"
    if not zip_path.exists():
        download_to_file(
            ghsl_tile_url(epoch, row, col),
            zip_path,
            timeout_s=timeout_s,
            label=f"GHSL tile R{row}_C{col}",
        )
    # A 200 is not proof: while its server is down JRC redirects every tile to a
    # web page, which lands here as the ``.zip``.
    if not zipfile.is_zipfile(zip_path):
        raise ValueError("The population data service is unavailable.")
    with zipfile.ZipFile(zip_path) as zf:
        members = [n for n in zf.namelist() if n.lower().endswith(".tif")]
        if not members:
            raise RuntimeError(f"GHSL tile {zip_path.name} contains no GeoTIFF")
        with zf.open(members[0]) as member:

            def copy_tile(part: Path) -> None:
                with part.open("wb") as output:
                    while chunk := member.read(1024 * 1024):
                        raise_if_aborted()
                        output.write(chunk)

            atomic_write(tif, copy_tile)
    return tif


def _require_tiles_on_the_lattice(tif_paths: list[Path]) -> None:
    """Every tile must be a 100 m raster whose edges sit on the product's lattice.
    ``merge`` rounds a tile's offset to whole pixels, so one that is off the grid would
    be shifted by up to half a pixel without a word, which is resampling."""
    import math

    import rasterio

    for path in tif_paths:
        with rasterio.open(path) as src:
            t = src.transform
            col = (t.c - _GHSL_GRID_X0) / _GHSL_PIXEL_M
            row = (_GHSL_GRID_Y0 - t.f) / _GHSL_PIXEL_M
            on_grid = (
                math.isclose(t.a, _GHSL_PIXEL_M, rel_tol=1e-9)
                and math.isclose(-t.e, _GHSL_PIXEL_M, rel_tol=1e-9)
                and abs(col - round(col)) < 1e-6
                and abs(row - round(row)) < 1e-6
            )
        if not on_grid:
            raise ValueError(
                f"GHSL tile {path.name} is not on the product's 100 m lattice (pixel "
                f"{t.a} x {-t.e} m, offset {col:.3f} x {row:.3f} px); it cannot be "
                "mosaicked without resampling."
            )


def _mosaic_clip(
    tif_paths: list[Path], bounds: tuple[float, float, float, float], out_path: Path
) -> None:
    """Mosaic ``tif_paths`` (tiles of one pixel grid) and clip to ``bounds`` (their
    CRS, snapped to that grid), writing a GeoTIFF to ``out_path``. Every output
    pixel is a source pixel, copied — no resampling. Handles one tile too."""
    import rasterio
    from rasterio.merge import merge

    from ghsci.imagery.ee_emulation import product_tags

    _require_tiles_on_the_lattice(tif_paths)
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
                dst.update_tags(**product_tags(_GHSL_SIZE_PX, _GHSL_ORIGIN))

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
    expected_sha256: str | None = None,
) -> Path:
    """GHSL GHS-POP 100 m World Mollweide: select the covering tile(s), download
    + unzip them, mosaic + clip to the AOI -> local ESRI:54009 GeoTIFF. One
    catalog artifact — the clip; the tiles are intermediates in its private
    staging and are discarded after the mosaic."""
    epoch = int(resolve_fetch_product(spec)["year"])
    import shutil

    from ghsci.loaders import _artifact_cache as ac

    # Decided before anything is downloaded: both failures below are about the AOI
    # alone and must not cost a download (or a mosaic allocation) to find out.
    tiles = ghsl_tiles_for_bbox(bbox)
    if not tiles:
        raise ValueError(
            f"GHSL GHS-POP has no land tiles covering the project AOI {bbox} (the AOI "
            "is entirely over ocean)."
        )
    if len(tiles) > _MAX_GHSL_TILES:
        raise ValueError(
            f"The project AOI {bbox} needs {len(tiles)} GHSL tiles (1,000 km squares), "
            f"more than the {_MAX_GHSL_TILES} an automatic download fetches. Use a "
            "smaller region, or upload a population raster."
        )

    clip_name = f"ghsl_E{epoch}_54009_100_{bbox_key(bbox)}.tif"
    # The tiles are part of the identity: a clip built from fewer tiles than the index
    # now names (a corrected index) must not be served for the same bbox.
    clip_key = ac.fingerprint(
        "population_ghsl_54009_100_clip",
        fetch_revision("ghsl"),
        epoch,
        bbox_key(bbox),
        *(f"R{row}_C{col}" for row, col in tiles),
    )
    bounds = ghsl_bounds(bbox)

    def _build(staging: Path) -> None:
        tile_dir = staging / "_tiles"
        tile_dir.mkdir()
        tifs = [
            _download_extract_ghsl_tile(epoch, row, col, tile_dir, spec.timeout_s)
            for row, col in tiles
        ]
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
            build=_held_to_pin(_build, clip_name, expected_sha256),
            artifact_key=clip_key,
            artifact_kind="population_clip",
            producer="ghsci.loaders.population_fetch",
            producer_version="1",
            input_manifest={
                "provider": "ghsl",
                "epoch": epoch,
                "bbox_key": bbox_key(bbox),
                "tiles": [f"R{row}_C{col}" for row, col in tiles],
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
    also_countries: Sequence[str] = (),
    cache_catalog_path: Path | None = None,
    cache_enabled: bool = True,
    report: dict[str, Any] | None = None,
    expected_sha256: str | None = None,
) -> Path:
    """Resolve the population ``fetch`` spec to a local GeoTIFF clipped to
    ``bbox_4326``, in the product's own CRS (see the module docstring). Routes by
    provider; raises ``ValueError`` for a WorldPop fetch without a country code.
    WorldPop is one raster per country: ``also_countries`` (ISO alpha-3) are the other
    countries the region reaches, whose rasters are mosaicked in without resampling;
    ``report`` receives which were read and which have no published raster.
    ``expected_sha256`` is the pinned copy: a clip built with other bytes is refused
    (``SourcePinUnavailable``) before it lands in the cache.
    With a catalog bound the bytes land as leased,
    budgeted Tier-1 artifacts (see module docstring); without one the plain
    filesystem primitive keeps tests and cache-disabled runs working."""
    if spec.provider == "worldpop":
        return _fetch_worldpop(
            spec,
            worldpop_countries(country_alpha2, also_countries),
            bbox_4326,
            cache_dir,
            cache_catalog_path=cache_catalog_path,
            cache_enabled=cache_enabled,
            report=report,
            expected_sha256=expected_sha256,
        )
    return _fetch_ghsl(
        spec,
        bbox_4326,
        cache_dir,
        cache_catalog_path=cache_catalog_path,
        cache_enabled=cache_enabled,
        expected_sha256=expected_sha256,
    )


def _held_to_pin(
    build: Callable[[Path], None], name: str, expected_sha256: str | None
) -> Callable[[Path], None]:
    """``build`` that refuses to publish a file other than the pinned copy."""
    if expected_sha256 is None:
        return build

    def held(staging: Path) -> None:
        build(staging)
        got = sha256_file(staging / name)
        if got != expected_sha256:
            raise SourcePinUnavailable(
                "Population",
                "the copy this project was prepared from is no longer served "
                f"(SHA-256 {expected_sha256}, now {got}); check for updates "
                "to select the current one",
            )

    return held


def product_url(
    spec: PopulationFetchSpec,
    bbox: tuple[float, float, float, float],
    country_alpha2: str | None,
    also_countries: Sequence[str] = (),
) -> str:
    """Where the product's data is served: the project's own country's file
    (WorldPop) or the first covering tile (GHSL)."""
    product = resolve_fetch_product(spec)
    if spec.provider == "worldpop":
        iso3 = worldpop_countries(country_alpha2, also_countries)[0]
        return worldpop_url(spec.variant, iso3, int(product["year"]))
    row, col = ghsl_tiles_for_bbox(bbox)[0]
    return ghsl_tile_url(int(product["year"]), row, col)


__all__ = [
    "PopulationFetchSpec",
    "alpha2_to_alpha3",
    "bbox_key",
    "fetch_population_raster",
    "fetch_revision",
    "ghsl_bounds",
    "resolve_fetch_product",
    "ghsl_tile_url",
    "ghsl_tiles_for_bbox",
    "nearest_ghsl_epoch",
    "product_url",
    "worldpop_countries",
    "worldpop_url",
]
