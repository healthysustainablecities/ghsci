"""UrbanHeatLoader: the satellite and population inputs of the heat vulnerability index.

ADR 0019, reviewed profile. The loader measures two stored layers, each built by a
loader of its own for the region's hot season (``ghsci.loaders.builtins.hot_season``):

- ``landsat_hot_season``: land surface temperature and albedo, on 30 m pixels;
- ``s2_hot_season``: NDVI and NDBI, on 40 m pixels, water masked as well as cloud.

It searches no scene and builds no composite. The season is the one the two layers were
built for. Each layer pins its own, so they can differ (a Green space setting moved one
layer's, or an update check reached one layer only); the loader then fails as
``SourcePinUnavailable``, whose remedy, the update check, moves both to one season.

Scene masks miss water: under thin cloud a sea pixel can pass as clear land, and with
every other scene of it masked as water, that one reading is its whole season. So a pixel
counts as land only if Sentinel-2 saw it as land regularly (``_land``), and only land
pixels enter a layer. Landsat's own count cannot say this: its temperature has fixed gaps
over dry land.

Each layer is then averaged over the squares of a ``scale_m`` lattice on multiples of
``scale_m`` in the region's own UTM zone (``metric_crs`` overrides it), which is the
published 1 km scale, each pixel counting by the share of it in the square
(``ghsci.imagery.zonal``). Population density is the project's own ``population_total``
over the same squares, each cell split over them by the share of it in each. A project
grid cell takes the coverage-weighted mean of the squares it touches, so the published
scale holds on any project grid.

Three inputs do not depend on the season:

- ``lcz_rank``: the local climate zone covering most of each square, ranked by the heat
  it keeps (``ghsci.imagery.lcz``). A rank has no mean, so a cell takes the rank covering
  most of it;
- ``popv_pct`` and ``cdr``: WorldPop's age structure of the year, on WorldPop's own 1 km
  pixels, as a ratio of coverage-weighted people, so that a pixel counts by how many
  people live in it;
- ``shdi`` and ``imr``: GRDI's components, from the copy the deployment keeps
  (``_grdi``), as a coverage-weighted mean of GRDI's own pixels.

Observations:

- ``grid_cell``: ``lst_c``, ``albedo``, ``ndvi_hot``, ``ndbi``, ``pop_density``,
  ``heat_land_share`` (the share of the squares' pixels that are land),
  ``lcz_rank``, ``popv_pct``, ``cdr``, ``shdi``, ``imr``;
- the unbuffered region: ``hot_season_start`` and ``hot_season_end``, ISO dates, the end
  being the day after the season.

A layer with no scene or no clear pixel, a region WorldPop does not cover, or a
deployment without its GRDI copy writes none of those keys, retires what an earlier run
wrote for them, and records why in the run's details, and the indicators that need them
are not scheduled.

The loader's own inputs are its sources (``resolve_source_with_context``), one part
each, and the project's pins: the GRDI copy (its files' SHA-256, or that the deployment
has none), the zone map (a published Zenodo file, which never changes) and WorldPop's
files, a part per country the region reaches (their SHA-256). An ordinary run reads what
is pinned, and fails with ``SourcePinUnavailable`` if that is gone: a GRDI copy put
there later, or a file WorldPop replaced, reaches the project only through "Check for
source updates". The season and its scenes are the layers' pins; heat reads no climate.

The loader is optional, because a run of every project reads public services. If a
layer loader failed, this step is skipped; if the zone map or the age structure cannot
be reached, it fails. Either way the phase succeeds with a warning, what an earlier run
wrote stays current, and the next run tries again.
"""

from __future__ import annotations

import logging
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from ghsci._hashing import canonical_digest, sha256_file, tagged_digest
from ghsci.domain import SourceUpdateMode
from ghsci.imagery.layers import Layer
from ghsci.loaders.builtins import _age_structure, _grdi, _upstreams, _urban_heat_legacy
from ghsci.loaders.builtins._heat_keys import OWN_PIXELS
from ghsci.loaders.builtins._layer_roles import (
    HEAT_SEASON,
    HOT_SEASON_RECIPE_VERSION,
    HOT_SEASON_SENTINEL2_RES_M,
    LANDSAT_HOT_SEASON,
    S2_HOT_SEASON,
    HeatMethod,
)
from ghsci.loaders.builtins._urban_heat_legacy import LEGACY_RESULT_KEYS
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.pins import URBAN_HEAT_DATASETS, SourcePinUnavailable
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
    ResolvedSource,
)
from ghsci.storage.interfaces.observation import ObservationWrite

_LOG = logging.getLogger(__name__)

#: The layers of each composite, and their units.
_LANDSAT_LAYERS = {"lst_c": "degC", "albedo": "fraction"}
_SENTINEL2_LAYERS = {"ndvi_hot": "NDVI", "ndbi": "NDBI"}
_DENSITY_KEY = "pop_density"
_LAND_SHARE_KEY = "heat_land_share"
_LCZ_KEY = "lcz_rank"
_VULNERABLE_KEY, _DEPENDENCY_KEY = "popv_pct", "cdr"
_SEASON_KEYS = ("hot_season_start", "hot_season_end")


def _own(layers: dict[str, str]) -> dict[str, str]:
    return {f"{key}{OWN_PIXELS}": unit for key, unit in layers.items()}


_CELL_KEYS = (
    *_LANDSAT_LAYERS,
    *_SENTINEL2_LAYERS,
    *_own(_LANDSAT_LAYERS),
    *_own(_SENTINEL2_LAYERS),
    _DENSITY_KEY,
    _LAND_SHARE_KEY,
    _LCZ_KEY,
    _VULNERABLE_KEY,
    _DEPENDENCY_KEY,
    *_grdi.LAYERS,
)
_RESULT_KEYS = tuple(LEGACY_RESULT_KEYS.values())
OBSERVATION_KEYS = (*_CELL_KEYS, *_RESULT_KEYS, *_SEASON_KEYS)
#: Legacy's inputs (``legacy_heat_index.INPUTS`` keys, and the land share) and the
#: observation and unit each is written as: the reviewed method's keys.
_LEGACY_INPUTS = {
    "lst": ("lst_c", "degC"),
    "lsa": ("albedo", "fraction"),
    "ndvi": ("ndvi_hot", "NDVI"),
    "ndbi": ("ndbi", "NDBI"),
    "lcz": (_LCZ_KEY, "rank"),
    "popd": (_DENSITY_KEY, "people/km2"),
    "popv": (_VULNERABLE_KEY, "percent_0_100"),
    "cdr": (_DEPENDENCY_KEY, "percent"),
    "shdi": ("shdi", "score_0_100"),
    "imr": ("imr", "score_0_100"),
    "land": (_LAND_SHARE_KEY, "fraction"),
}

#: Land is seen at least this share of how often the region's most-seen pixels are, the
#: top 5 % of them, a pass counting once: at most 1.5 times a typical pixel. Over seven
#: cities 0.25 moves a temperature range under 0.1 °C but takes mostly land squares out
#: of the range in cities 0.1 leaves alone (METHODOLOGY_DECISIONS.md, the heat scale).
_LAND_SEEN_SHARE = 0.1
_MOST_SEEN_PERCENTILE = 95

#: The source parts, and the names the Data page credits them by.
_GRDI, _LCZ, _AGE = "grdi", "lcz", "age_structure"
_DATASETS = URBAN_HEAT_DATASETS


class UrbanHeatLoaderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    year: int = Field(ge=2017, le=2100)
    """The year of the age structure. The season is the layers', and can be an earlier
    year's."""

    scale_m: float = Field(default=1000.0, gt=0)
    """Side of the squares each layer is averaged over (published 1000)."""

    metric_crs: str | None = None
    """The CRS of those squares (empty: the local UTM zone)."""

    region_record_ref: str = "project_region"
    """The unbuffered region: the hot season's observations are written on it."""

    acquisition_region_record_ref: str = "project_region"
    """The region the layers cover (the buffered one when a buffer is set): the
    squares, the age structure and the deprivation index are read over it."""

    age_countries: list[str] | None = None
    """Injected by ``resolve_runtime_params``: the countries the acquisition region
    reaches, whose age structure is read."""

    fetch_cache_dir: str | None = None
    """Injected by the resolver: the shared download store's root, where WorldPop's
    files are kept (how they are read, not what: out of the reuse key). Without it
    the source is checked in a temporary folder and ``derive`` downloads again."""

    method: HeatMethod = "reviewed"
    """``reviewed`` (the published profile), or legacy's index on legacy's grids:
    ``legacy_open`` (open data) or ``legacy_ee`` (Earth Engine). Not a setting yet."""

    window: tuple[str, str] | None = None
    """Injected under a legacy method: ``heat_season``'s window."""

    legacy_scale_m: float | None = None
    """Injected under a legacy method: legacy's grid side, ``heat_season``'s."""

    region_wkt: str | None = None
    """Injected under a legacy method: the unbuffered region (EPSG:4326)."""

    buffered_wkt: str | None = None
    """Injected under a legacy method: the acquisition region (EPSG:4326)."""

    buffer_m: float | None = None
    """Injected under a legacy method: the region's buffer (metres), 0 without one."""

    population_sha256: str | None = None
    """Injected under a legacy method: the digest of the population raster the grid
    read in this apply. Legacy reads population density from a raster; heat reads the
    grid's, so a raster whose bytes changed under identical grid rows re-keys heat."""


class UrbanHeatExpectations(ExpectationSet):
    expected_min_observations: int = 0
    """``0``: a season with no clear scene and no population writes none."""


def _cells(grid_result: LoaderRunResult) -> list[Any]:
    return [
        f for f in grid_result.applied.get("features", []) if f.type_slug == "grid_cell"
    ]


def _population(grid_result: LoaderRunResult, cells: list[Any]) -> np.ndarray:
    """Each cell's ``population_total``, 0 without one."""
    population = {
        o.feature_id: float(o.value_numeric)
        for o in grid_result.applied.get("observations", [])
        if o.attribute_key == "population_total" and o.value_numeric is not None
    }
    return np.array([population.get(cell.id, 0.0) for cell in cells])


def _people(grid_result: LoaderRunResult) -> tuple[np.ndarray, list[Any]]:
    """The project's cells' people and geometries (EPSG:4326), in the grid's order."""
    cells = _cells(grid_result)
    geometries = [_upstreams.decode_wkb_hex(f.geometry_wkb_hex) for f in cells]
    return _population(grid_result, cells), geometries


def _density(
    grid_result: LoaderRunResult, cells: list[Any], geometries: list[Any], lattice: Any
) -> np.ndarray:
    """People per km² in each square of ``lattice``: the project's ``population_total``,
    each cell split over the squares by the share of its area in each. A cell with no
    such observation counts 0."""
    import shapely

    from ghsci.spatial.geo import reproject_many

    density = np.zeros(lattice.width * lattice.height)
    if cells:
        metric = reproject_many(geometries, src_crs="EPSG:4326", dst_crs=lattice.crs)
        squares = np.array(lattice.squares(), dtype=object)
        square_at, cell_at = shapely.STRtree(metric).query(
            squares, predicate="intersects"
        )
        share = np.minimum(
            shapely.area(shapely.intersection(squares[square_at], metric[cell_at]))
            / shapely.area(metric[cell_at]),
            1.0,
        )
        people = _population(grid_result, cells)
        np.add.at(density, square_at, people[cell_at] * share)
    return np.asarray(density.reshape(lattice.shape) / (lattice.res / 1000) ** 2)


def _block_mean(
    pixels: np.ndarray, profile: dict[str, Any], lattice: Any
) -> np.ndarray:
    """``pixels``, NaN where empty, averaged over the squares of ``lattice``, each pixel
    counting by the share of it in the square."""
    from ghsci.imagery.zonal import band_means

    means = band_means(
        pixels[np.newaxis], profile, lattice.squares(), geometry_crs=lattice.crs
    )
    return means[:, 0].reshape(lattice.shape)


def _land(sentinel2: Layer) -> tuple[np.ndarray, dict[str, Any]]:
    """The pixels of the Sentinel-2 layer that are land, 1 or 0, and their profile."""
    readings = sentinel2.count("ndvi")
    seen = readings[readings > 0]
    usual = np.percentile(seen, _MOST_SEEN_PERCENTILE) if seen.size else np.inf
    land = (readings >= _LAND_SEEN_SHARE * usual).astype(np.float32)
    return land, sentinel2.profile


def _land_pixels(
    layer: Layer,
    names: tuple[str, str],
    land: tuple[np.ndarray, dict[str, Any]],
) -> list[np.ndarray]:
    """The two bands of a layer on its own pixels, NaN off the land."""
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    mask, mask_profile = land
    profile = layer.profile
    on_pixels = np.zeros((profile["height"], profile["width"]), np.float32)
    reproject(
        mask,
        on_pixels,
        src_transform=mask_profile["transform"],
        src_crs=mask_profile["crs"],
        dst_transform=profile["transform"],
        dst_crs=profile["crs"],
        resampling=Resampling.average,
    )
    return [np.where(on_pixels >= 0.5, layer.band(name), np.nan) for name in names]


def _measured(
    pixels: list[np.ndarray],
    profile: dict[str, Any],
    lattice: Any,
    geometries: list[Any],
) -> tuple[list[np.ndarray], list[np.ndarray]]:
    """Two bands of a layer, measured twice from the same pixels: over the squares of
    the lattice, which is what the index reads, and over each cell itself, which is
    what the satellite saw there. One has the method's scale; the other keeps the
    layer's detail, for a map of the input."""
    from ghsci.imagery.zonal import band_means

    squares = [_block_mean(band, profile, lattice) for band in pixels]
    cells = band_means(np.stack(pixels).astype(np.float32), profile, geometries)
    return squares, [cells[:, column] for column in range(len(pixels))]


def _age_year(year: int) -> int:
    return min(year, _age_structure.LAST_YEAR)


def _age_files(
    p: UrbanHeatLoaderParams,
    base: Path,
    *,
    cache_catalog_path: Path | None,
    cache_enabled: bool,
    force: bool,
    pinned: Mapping[str, ResolvedSource] | None = None,
) -> dict[str, dict[int | str, Path] | None]:
    """Each country's WorldPop files, ``None`` for one WorldPop publishes none of.
    A pinned country's files are read from the copy kept of them, which another
    project's update check never replaces; any files read are kept so."""
    from ghsci.loaders import _artifact_cache as ac

    if p.age_countries is None:
        raise ValueError("UrbanHeatLoader: resolve_runtime_params must run first")
    files: dict[str, dict[int | str, Path] | None] = {}
    for iso3 in p.age_countries:
        key, landing, names = _age_structure.slot(iso3, _age_year(p.year), base)
        pin = (pinned or {}).get(_age_part(iso3))
        root = (
            None
            if pin is None or force
            else ac.kept_copy(
                cache_enabled=cache_enabled,
                cache_catalog_path=cache_catalog_path,
                landing_dir=landing,
                artifact_key=key,
                content_id=pin.identity_sha256,
            )
        )
        if root is not None:
            files[iso3] = {age: root / name for age, name in names.items()}
            continue
        bands = files[iso3] = _age_structure.national_files(
            iso3,
            _age_year(p.year),
            base=base,
            cache_catalog_path=cache_catalog_path,
            cache_enabled=cache_enabled,
            force=force,
        )
        if bands is not None:
            ac.keep_copy(
                cache_enabled=cache_enabled,
                cache_catalog_path=cache_catalog_path,
                landing_dir=landing,
                artifact_key=key,
                content_id=_age_identity(bands)[0],
                root=next(iter(bands.values())).parent,
                members=list(names.values()),
                artifact_kind=_age_structure.NAMESPACE,
                producer="ghsci.loaders.urban_heat",
            )
    return files


def _age_part(iso3: str) -> str:
    """A country's source part: each is pinned, kept and moved on its own."""
    return f"{_AGE}/{iso3}"


def _age_identity(bands: dict[int | str, Path] | None) -> tuple[str, str | None]:
    """A country's identity, the SHA-256 of each age band's file (or that WorldPop
    publishes none), and the first band's SHA-256: one member of the country's
    cached artifact, which is how a pin keeps the whole artifact out of the cache
    budget (``cache_retained_artifacts``)."""
    if bands is None:
        return tagged_digest("worldpop_age_structure_none"), None
    digests = {str(member): sha256_file(path) for member, path in bands.items()}
    return tagged_digest("worldpop_age_structure", digests), digests["0"]


def _age_bands(
    ctx: LoaderContext,
    p: UrbanHeatLoaderParams,
    sources: Mapping[str, ResolvedSource],
    acquisition: Any,
    details: dict[str, Any],
) -> tuple[np.ndarray, dict[str, Any]] | None:
    """WorldPop's four age groups over ``acquisition`` from the files ``sources``
    resolved, and their profile; in ``details`` the countries they read. None
    without a country WorldPop publishes."""
    from ghsci.loaders import _artifact_cache as ac

    # the files resolved, as kept: a cache hit, or (cache off, or no store to
    # resolve them in) downloaded once more, and checked to be the same
    files = _age_files(
        p,
        ac.durable_base(ctx, _age_structure.NAMESPACE, tier=1),
        cache_catalog_path=ctx.cache_catalog_path,
        cache_enabled=ctx.cache_enabled,
        force=False,
        pinned=sources,
    )
    for iso3, country in files.items():
        if _age_identity(country)[0] != sources[_age_part(iso3)].identity_sha256:
            raise SourcePinUnavailable(
                _DATASETS[_AGE],
                f"{iso3}: the files read are not the ones this run resolved",
            )
    published = {iso3: found for iso3, found in files.items() if found is not None}
    details["worldpop"] = {
        "release": _age_structure.RELEASE,
        "year": _age_year(p.year),
        "countries": list(published),
        "countries_without_product": [i for i in files if i not in published],
    }
    if not published:
        _LOG.warning("urban_heat: no WorldPop age structure reaches the region")
        return None
    return _age_structure.age_groups(list(published.values()), acquisition.bounds)


def _demography(
    ctx: LoaderContext,
    p: UrbanHeatLoaderParams,
    sources: Mapping[str, ResolvedSource],
    acquisition: Any,
    geometries: list[Any],
    details: dict[str, Any],
) -> dict[str, tuple[str, np.ndarray]]:
    """``popv_pct`` and ``cdr`` per cell from the files ``sources`` resolved, and in
    ``details`` the countries they read. None without a country WorldPop
    publishes."""
    from ghsci.imagery.zonal import band_means

    ages = _age_bands(ctx, p, sources, acquisition, details)
    if ages is None:
        return {}
    bands, profile = ages
    vulnerable, dependency = _age_structure.rates(
        band_means(bands[:4], profile | {"count": 4}, geometries)
    )
    return {
        _VULNERABLE_KEY: ("percent_0_100", vulnerable),
        _DEPENDENCY_KEY: ("percent", dependency),
    }


def _deprivation(
    missing: list[str],
    acquisition: Any,
    geometries: list[Any],
    details: dict[str, Any],
) -> dict[str, tuple[str, np.ndarray]]:
    """``shdi`` and ``imr`` per cell, and in ``details`` what kept them from being
    written. None without the deployment's copy, or outside GRDI's extent."""
    from ghsci.imagery.zonal import band_means

    details["grdi"] = {"version": _grdi.VERSION, "missing_files": missing}
    layers = None if missing else _grdi.read(_grdi.directory(), acquisition.bounds)
    if layers is None:
        _LOG.warning("urban_heat: no GRDI for the region: missing %s", missing)
        return {}
    means = band_means(*layers, geometries)
    return {
        key: ("score_0_100", means[:, column])
        for column, key in enumerate(_grdi.LAYERS)
    }


def _grdi_source(
    selector: str, year: int, pin: ResolvedSource | None
) -> ResolvedSource:
    """The deployment's GRDI copy, by its files' SHA-256 (``_grdi.read`` checks the
    bytes against them), or that it has none. A pin of no copy stays so when one is
    put there later; a pinned copy that is gone fails by name."""
    missing = _grdi.missing_files(_grdi.directory())
    absent = tagged_digest("grdi_absent", year)
    current = (
        absent
        if missing
        else tagged_digest("grdi", _grdi.VERSION, [d for _, d in _grdi.LAYERS.values()])
    )
    if pin is not None:
        if pin.identity_sha256 not in (absent, current):
            raise SourcePinUnavailable(
                _DATASETS[_GRDI],
                "the copy this project was prepared from is no longer on this "
                f"deployment (missing: {', '.join(missing) or 'none, but it differs'})",
            )
        return pin
    return ResolvedSource(
        source_key=selector,
        provider="local",
        source_uri=str(_grdi.directory()),
        identity_sha256=current,
        resolved_at=datetime.now(UTC),
        metadata={"missing_files": missing},
    )


def _lcz_source(selector: str) -> ResolvedSource:
    """The zone map: a published Zenodo file never changes, so its address names its
    bytes, and nothing is read to resolve it."""
    from ghsci.imagery import lcz

    return ResolvedSource(
        source_key=selector,
        provider="zenodo",
        source_uri=lcz.URL,
        identity_sha256=tagged_digest("lcz_map", lcz.URL, lcz.VERSION),
        resolved_at=datetime.now(UTC),
        metadata={"version": lcz.VERSION},
    )


def _age_source(
    selector: str,
    p: UrbanHeatLoaderParams,
    iso3: str,
    pin: ResolvedSource | None,
    bands: dict[int | str, Path] | None,
) -> ResolvedSource:
    """A country's WorldPop files, by their SHA-256. A pinned country that WorldPop
    now serves other bytes of fails by name."""
    identity, content = _age_identity(bands)
    if pin is not None:
        if pin.identity_sha256 != identity:
            raise SourcePinUnavailable(
                _DATASETS[_AGE],
                f"{iso3}: the files this project was prepared from are no longer "
                "served as they were",
            )
        return pin
    return ResolvedSource(
        source_key=selector,
        provider="worldpop",
        source_uri=_age_structure.URL,
        identity_sha256=identity,
        content_sha256=content,
        resolved_at=datetime.now(UTC),
        metadata={
            "release": _age_structure.RELEASE,
            "year": _age_year(p.year),
            "iso3": iso3,
            "published": bands is not None,
            # WorldPop republishes a file at the same address
            "replaced_in_place": True,
        },
    )


@source_loader(
    provider="derived",
    integration_role="urban_heat",
    upstream_loaders=["region", "raster_grid", LANDSAT_HOT_SEASON, S2_HOT_SEASON],
    optional_upstream_loaders=[HEAT_SEASON],
    transformation_steps=["derive"],
    standardized_contract="raster_v1",
    produces_observation_keys=list(OBSERVATION_KEYS),
    parameters=UrbanHeatLoaderParams,
    expectation_set=UrbanHeatExpectations,
    required=False,
)
class UrbanHeatLoader:
    """The heat index's satellite and population inputs as observations on grid cells
    and the region (see the module docstring)."""

    @classmethod
    def resolve_runtime_params(
        cls,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """The countries the acquisition region reaches: they choose WorldPop's
        files, so the selector names them. Nothing is downloaded here."""
        from ghsci.loaders.builtins._population_countries import countries_reaching

        p = UrbanHeatLoaderParams.model_validate(params)
        acquisition = _upstreams.region_polygon(
            upstreams["region"],
            p.acquisition_region_record_ref,
            loader_name="UrbanHeatLoader",
        )
        params = params | {"age_countries": countries_reaching(acquisition)}
        if p.method == "reviewed":
            return params
        return _urban_heat_legacy.runtime(p, params, upstreams)

    @classmethod
    def source_selector(cls, params: dict[str, Any]) -> dict[str, str]:
        """What chooses each input's files, with the revision of how they are
        fetched."""
        from ghsci.imagery import lcz

        p = UrbanHeatLoaderParams.model_validate(params)
        if p.method != "reviewed":
            return _urban_heat_legacy.selectors(p)
        if p.age_countries is None:
            raise ValueError("UrbanHeatLoader: resolve_runtime_params must run first")
        return {
            _GRDI: tagged_digest("urban_heat_grdi_v1", _grdi.VERSION, p.year),
            _LCZ: tagged_digest("urban_heat_lcz_v1", lcz.URL, lcz.VERSION),
            **{
                _age_part(iso3): tagged_digest(
                    "urban_heat_age_structure_v1",
                    _age_structure.URL,
                    _age_structure.TOTAL_URL,
                    _age_structure.RELEASE,
                    _age_year(p.year),
                    iso3,
                )
                for iso3 in p.age_countries
            },
        }

    @classmethod
    def resolve_source_with_context(
        cls,
        params: dict[str, Any],
        *,
        cache_catalog_path: Path | None,
        cache_enabled: bool,
        source_update_mode: SourceUpdateMode,
        pinned: Mapping[str, ResolvedSource],
    ) -> dict[str, ResolvedSource]:
        """The pinned inputs, checked to be still there as they were, or (no pin,
        or an update check) the ones there now: reuse skips ``derive``, so what it
        reads is decided here. An update check downloads WorldPop's files again."""
        p = UrbanHeatLoaderParams.model_validate(params)
        if p.method == "legacy_ee":
            return _urban_heat_legacy.ee_sources(p, pinned)
        selectors = cls.source_selector(params)

        def ages(base: Path, catalog: Path | None) -> dict[str, ResolvedSource]:
            files = _age_files(
                p,
                base,
                cache_catalog_path=catalog,
                cache_enabled=cache_enabled,
                force=source_update_mode != "use_available",
                pinned=pinned,
            )
            return {
                _age_part(iso3): _age_source(
                    selectors[_age_part(iso3)],
                    p,
                    iso3,
                    pinned.get(_age_part(iso3)),
                    bands,
                )
                for iso3, bands in files.items()
            }

        if p.fetch_cache_dir is None or not cache_enabled:
            # nowhere to keep them (the cache off writes nothing to the shared
            # store): checked here, and downloaded again by derive
            with tempfile.TemporaryDirectory() as tmp:
                age_sources = ages(Path(tmp), None)
        else:
            age_sources = ages(
                Path(p.fetch_cache_dir) / _age_structure.NAMESPACE, cache_catalog_path
            )
        found = {
            _GRDI: _grdi_source(selectors[_GRDI], p.year, pinned.get(_GRDI)),
            _LCZ: pinned.get(_LCZ) or _lcz_source(selectors[_LCZ]),
            **age_sources,
        }
        if p.method == "legacy_open":
            found["water"] = _urban_heat_legacy.water_source(
                p,
                pinned.get("water"),
                cache_catalog_path=cache_catalog_path,
                cache_enabled=cache_enabled,
                force=source_update_mode != "use_available",
            )
        return found

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        from rasterio.warp import transform_bounds

        from ghsci.imagery import lcz
        from ghsci.imagery.grid import Grid
        from ghsci.imagery.zonal import squares_to_cells
        from ghsci.loaders import _artifact_cache as ac
        from ghsci.roi._geometry import resolve_metric_crs

        params, sources = ctx.params, ctx.resolved_sources
        if not sources:
            # the runner always resolves them; a direct caller does so here
            params = self.resolve_runtime_params(
                params
                | {
                    "fetch_cache_dir": str(
                        ac.durable_base(ctx, _age_structure.NAMESPACE, tier=1).parent
                    )
                },
                upstreams,
            )
            sources = self.resolve_source_with_context(
                params,
                cache_catalog_path=ctx.cache_catalog_path,
                cache_enabled=ctx.cache_enabled,
                source_update_mode=ctx.source_update_mode,
                pinned={},
            )
        p = UrbanHeatLoaderParams.model_validate(params)
        region_result: LoaderRunResult = upstreams["region"]
        region = _upstreams.region_feature(
            region_result, p.region_record_ref, loader_name="UrbanHeatLoader"
        )
        acquisition = _upstreams.region_polygon(
            region_result,
            p.acquisition_region_record_ref,
            loader_name="UrbanHeatLoader",
        )
        if p.method != "reviewed":
            details: dict[str, Any] = {}
            columns = _urban_heat_legacy.derive(ctx, p, upstreams, sources, details)
            window = details["hot_season"]
            return _batch(ctx, region, upstreams, columns, details, window)
        landsat = Layer.from_upstream(upstreams[LANDSAT_HOT_SEASON], LANDSAT_HOT_SEASON)
        sentinel2 = Layer.from_upstream(upstreams[S2_HOT_SEASON], S2_HOT_SEASON)
        if landsat.period != sentinel2.period:
            # Each layer pins its own season: a setting that chooses one layer's
            # (Green space's cloud limit), or an update check that reached one
            # layer only, leaves them apart, and every rerun reads the same two
            # pins. The update check resolves both from one day, legacy's rule.
            raise SourcePinUnavailable(
                "hot season",
                "the two hot-season layers were built for different seasons "
                f"({landsat.period} and {sentinel2.period}); check for source "
                "updates to bring both to the latest season",
            )
        start, end = sentinel2.period
        details = {
            "recipe_version": HOT_SEASON_RECIPE_VERSION,
            "season": sentinel2.meta["season"]["rule"],
            "hot_season": [start, end],
            "monthly_tasmax": sentinel2.meta["season"]["monthly_tasmax"],
        }
        for name, layer in (("landsat", landsat), ("sentinel2", sentinel2)):
            details[f"{name}_scene_ids"] = layer.meta["scene_ids"]
            details[f"{name}_scenes_with_clear_pixels"] = layer.meta[
                "scenes_with_clear_pixels"
            ]
        # the squares: fixed by the region, so a change in the scene mix cannot move them
        metric_crs = resolve_metric_crs(acquisition, p.metric_crs)
        bounds = transform_bounds("EPSG:4326", metric_crs, *acquisition.bounds)
        lattice = Grid.covering(metric_crs, bounds, p.scale_m)
        details |= {
            "metric_crs": metric_crs,
            "scale_m": p.scale_m,
            "sentinel2_resolution_m": HOT_SEASON_SENTINEL2_RES_M,
        }

        cells = _cells(upstreams["raster_grid"])
        geometries = [_upstreams.decode_wkb_hex(f.geometry_wkb_hex) for f in cells]
        density = _density(upstreams["raster_grid"], cells, geometries, lattice)
        empty = np.full(lattice.shape, np.nan)
        none = np.full(len(cells), np.nan)
        thermal, indices, land_share = [empty, empty], [empty, empty], empty
        own_thermal, own_indices = [none, none], [none, none]
        if sentinel2.path is None:
            if landsat.path is not None:
                # no land mask to apply: every pixel of the layer's two means
                thermal, own_thermal = _measured(
                    [landsat.band("lst_c"), landsat.band("albedo")],
                    landsat.profile,
                    lattice,
                    geometries,
                )
        else:
            land = _land(sentinel2)
            land_share = _block_mean(*land, lattice)
            indices, own_indices = _measured(
                _land_pixels(sentinel2, ("ndvi", "ndbi"), land),
                sentinel2.profile,
                lattice,
                geometries,
            )
            if landsat.path is not None:
                thermal, own_thermal = _measured(
                    _land_pixels(landsat, ("lst_c", "albedo"), land),
                    landsat.profile,
                    lattice,
                    geometries,
                )
        keys = {
            **_LANDSAT_LAYERS,
            **_SENTINEL2_LAYERS,
            _DENSITY_KEY: "people/km2",
            _LAND_SHARE_KEY: "fraction",
        }
        stats = squares_to_cells(
            np.stack([*thermal, *indices, density, land_share]), lattice, geometries
        )
        columns = {
            key: (unit, stats[:, column])
            for column, (key, unit) in enumerate(keys.items())
        }
        # the satellite layers on each cell's own pixels, for the maps of the inputs
        columns |= {
            key: (unit, values)
            for (key, unit), values in zip(
                (_own(_LANDSAT_LAYERS) | _own(_SENTINEL2_LAYERS)).items(),
                [*own_thermal, *own_indices],
                strict=True,
            )
        }

        # the zone map clipped to the squares: a source, as an image block is, so only
        # fresh sources read the map again
        zone_inputs = {"source": lcz.URL, "pixels": "native"}
        zone_key = canonical_digest(
            {
                "recipe": HOT_SEASON_RECIPE_VERSION,
                "sensor": "lcz",
                "grid": lattice.__dict__,
                **zone_inputs,
            }
        )
        zones = ac.get_or_build_cached(
            ctx,
            ac.durable_base(ctx, "urban_heat", tier=2) / zone_key[:16],
            ["lcz.tif"],
            lambda staging: lcz.clip(lattice, staging / "lcz.tif"),
            artifact_key=zone_key,
            artifact_kind="lcz_zones",
            producer="ghsci.loaders.urban_heat",
            producer_version=HOT_SEASON_RECIPE_VERSION,
            input_manifest=zone_inputs | {"grid": lattice.__dict__},
            force=ctx.source_update_mode == "force_redownload",
        )
        details |= {"lcz_version": lcz.VERSION, "lcz_cache": zones.outcome}
        ranks = lcz.heat_rank(zones.root_path / "lcz.tif", lattice)
        columns[_LCZ_KEY] = ("rank", lcz.cell_rank(ranks, lattice, geometries))

        columns |= _demography(ctx, p, sources, acquisition, geometries, details)
        columns |= _deprivation(
            sources[_GRDI].metadata["missing_files"], acquisition, geometries, details
        )
        batch = _batch(ctx, region, upstreams, columns, details, [start, end])
        # a reused run never opens it: declared, it survives the run's pruning
        batch.required_artifacts.append(ac.required_artifact(zones, ["lcz.tif"]))
        return batch


def _batch(
    ctx: LoaderContext,
    region: Any,
    upstreams: dict[str, Any],
    columns: dict[str, tuple[str, np.ndarray]],
    details: dict[str, Any],
    season: list[str],
) -> CuratedWriteBatch:
    """The season on the region and each column (its unit and per-cell values, in
    the raster grid's order) on the cells; every cell key not written retired."""
    cells = _cells(upstreams["raster_grid"])

    def obs(feature: Any, attribute: str, **value: Any) -> ObservationWrite:
        return ObservationWrite(
            feature_id=feature.id,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            attribute_key=attribute,
            valid_from=ctx.started_at,
            lineage_json={"hot_season": season},
            **value,
        )

    out = [
        obs(region, key, value_type="text", value_text=day)
        for key, day in zip(_SEASON_KEYS, season, strict=True)
    ]
    written = []
    for key, (unit, values) in columns.items():
        if not np.isfinite(values).any():
            continue
        written.append(key)
        out += [
            obs(
                cell,
                key,
                value_type="numeric",
                value_numeric=float(value) if np.isfinite(value) else None,
                quality_flag="ok" if np.isfinite(value) else "null",
                unit=unit,
            )
            for cell, value in zip(cells, values, strict=True)
        ]
    # these rows sit on features other loaders keep: an unwritten key would otherwise
    # stay current from an earlier run, and keep its indicators scheduled; each
    # method's keys the other does not write go the same way
    return CuratedWriteBatch(
        observations=out,
        retired_observation_scopes=[
            ("grid_cell", key)
            for key in (*_CELL_KEYS, *_RESULT_KEYS)
            if key not in written
        ],
        details_json=details | {"keys_written": written},
    )


__all__ = [
    "OBSERVATION_KEYS",
    "UrbanHeatExpectations",
    "UrbanHeatLoader",
    "UrbanHeatLoaderParams",
]
