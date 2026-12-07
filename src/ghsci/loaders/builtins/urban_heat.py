"""UrbanHeatLoader: the satellite and population inputs of the heat vulnerability index.

ADR 0019, reviewed profile. The loader measures two stored layers, each built by a
loader of its own for the region's hot season (``ghsci.loaders.builtins.hot_season``):

- ``landsat_hot_season``: land surface temperature and albedo, on 30 m pixels;
- ``s2_hot_season``: NDVI and NDBI, on 40 m pixels, water masked as well as cloud.

It searches no scene and builds no composite. The season is the one the two layers were
built for; if they differ (a run that crossed the day after a season ended) the loader
stops, and the next run agrees.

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

Whether the deployment holds GRDI is the loader's source
(``resolve_source_with_context``), in its reuse key: a copy put there later is seen.

The loader is optional, because a run of every project reads public services. If a
layer loader failed, this step is skipped; if the zone map or the age structure cannot
be reached, it fails. Either way the phase succeeds with a warning, what an earlier run
wrote stays current, and the next run tries again.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from ghsci._hashing import canonical_digest, tagged_digest
from ghsci.domain import SourceUpdateMode
from ghsci.imagery.layers import Layer
from ghsci.loaders.builtins import _age_structure, _grdi, _upstreams
from ghsci.loaders.builtins._layer_roles import (
    HOT_SEASON_RECIPE_VERSION,
    HOT_SEASON_SENTINEL2_RES_M,
    LANDSAT_HOT_SEASON,
    S2_HOT_SEASON,
)
from ghsci.loaders.decorator import source_loader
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

#: What marks a satellite layer measured on a cell's own pixels, beside the same key
#: on the squares of the index.
OWN_PIXELS = "_cell"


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
OBSERVATION_KEYS = (*_CELL_KEYS, *_SEASON_KEYS)

#: Land is seen at least this share of how often the region's most-seen pixels are, the
#: top 5 % of them, a pass counting once: at most 1.5 times a typical pixel. Over seven
#: cities 0.25 moves a temperature range under 0.1 °C but takes mostly land squares out
#: of the range in cities 0.1 leaves alone (METHODOLOGY_DECISIONS.md, the heat scale).
_LAND_SEEN_SHARE = 0.1
_MOST_SEEN_PERCENTILE = 95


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


class UrbanHeatExpectations(ExpectationSet):
    expected_min_observations: int = 0
    """``0``: a season with no clear scene and no population writes none."""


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
        population = {
            o.feature_id: float(o.value_numeric)
            for o in grid_result.applied.get("observations", [])
            if o.attribute_key == "population_total" and o.value_numeric is not None
        }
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
        people = np.array([population.get(cell.id, 0.0) for cell in cells])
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


def _demography(
    ctx: LoaderContext,
    year: int,
    acquisition: Any,
    geometries: list[Any],
    details: dict[str, Any],
) -> dict[str, tuple[str, np.ndarray]]:
    """``popv_pct`` and ``cdr`` per cell, and in ``details`` the countries they read.
    None without a country WorldPop publishes."""
    from ghsci.imagery.zonal import band_means
    from ghsci.loaders.builtins._population_countries import countries_reaching

    year = min(year, _age_structure.LAST_YEAR)
    files = {
        iso3: _age_structure.national_files(ctx, iso3, year)
        for iso3 in countries_reaching(acquisition)
    }
    published = {iso3: found for iso3, found in files.items() if found is not None}
    details["worldpop"] = {
        "release": _age_structure.RELEASE,
        "year": year,
        "countries": list(published),
        "countries_without_product": [i for i in files if i not in published],
    }
    if not published:
        _LOG.warning("urban_heat: no WorldPop age structure reaches the region")
        return {}
    bands, profile = _age_structure.age_groups(
        list(published.values()), acquisition.bounds
    )
    vulnerable, dependency = _age_structure.rates(
        band_means(bands, profile, geometries)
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


def _grdi_source(year: int) -> ResolvedSource:
    """Whether this deployment holds GRDI: read by the reuse key, so that a copy put
    there later is seen, and by ``derive``."""
    missing = _grdi.missing_files(_grdi.directory())
    return ResolvedSource(
        source_key=f"urban_heat/{year}",
        provider="local",
        source_uri=str(_grdi.directory()),
        identity_sha256=tagged_digest("grdi", missing),
        resolved_at=datetime.now(UTC),
        metadata={"grdi_missing": missing},
    )


@source_loader(
    provider="derived",
    integration_role="urban_heat",
    upstream_loaders=["region", "raster_grid", LANDSAT_HOT_SEASON, S2_HOT_SEASON],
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
    def resolve_source_with_context(
        cls,
        params: dict[str, Any],
        *,
        cache_catalog_path: Path | None,
        cache_enabled: bool,
        source_update_mode: SourceUpdateMode,
    ) -> ResolvedSource:
        """Whether this deployment holds GRDI, read whatever ``source_update_mode``
        says: reuse skips ``derive``, so a copy put there later would go unseen."""
        p = UrbanHeatLoaderParams.model_validate(params)
        return _grdi_source(p.year)

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        from rasterio.warp import transform_bounds

        from ghsci.imagery import lcz
        from ghsci.imagery.grid import Grid
        from ghsci.imagery.zonal import squares_to_cells
        from ghsci.loaders import _artifact_cache as ac
        from ghsci.roi._geometry import resolve_metric_crs

        p = UrbanHeatLoaderParams.model_validate(ctx.params)
        region_result: LoaderRunResult = upstreams["region"]
        region = _upstreams.region_feature(
            region_result, p.region_record_ref, loader_name="UrbanHeatLoader"
        )
        acquisition = _upstreams.region_polygon(
            region_result,
            p.acquisition_region_record_ref,
            loader_name="UrbanHeatLoader",
        )
        landsat = Layer.from_upstream(upstreams[LANDSAT_HOT_SEASON], LANDSAT_HOT_SEASON)
        sentinel2 = Layer.from_upstream(upstreams[S2_HOT_SEASON], S2_HOT_SEASON)
        if landsat.period != sentinel2.period:
            raise ValueError(
                "UrbanHeatLoader: the two hot-season layers were built for different "
                f"seasons ({landsat.period} and {sentinel2.period}): a season ended "
                "between them. Run again."
            )
        start, end = sentinel2.period
        # The runner always supplies it; a direct caller resolves it here.
        source = ctx.resolved_source or _grdi_source(p.year)
        details: dict[str, Any] = {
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

        cells = [
            f
            for f in upstreams["raster_grid"].applied.get("features", [])
            if f.type_slug == "grid_cell"
        ]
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

        columns |= _demography(ctx, p.year, acquisition, geometries, details)
        columns |= _deprivation(
            source.metadata["grdi_missing"], acquisition, geometries, details
        )

        def obs(feature: Any, attribute: str, **value: Any) -> ObservationWrite:
            return ObservationWrite(
                feature_id=feature.id,
                source_id=ctx.source_id,
                ingestion_run_id=ctx.ingestion_run_id,
                attribute_key=attribute,
                valid_from=ctx.started_at,
                lineage_json={"hot_season": details["hot_season"]},
                **value,
            )

        out = [
            obs(region, key, value_type="text", value_text=day)
            for key, day in zip(_SEASON_KEYS, (start, end), strict=True)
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
        # stay current from an earlier run, and keep its indicators scheduled
        return CuratedWriteBatch(
            observations=out,
            retired_observation_scopes=[
                ("grid_cell", key) for key in _CELL_KEYS if key not in written
            ],
            details_json=details | {"keys_written": written},
            # a reused run never opens it: declared, it survives the run's pruning
            required_artifacts=[ac.required_artifact(zones, ["lcz.tif"])],
        )


__all__ = [
    "OBSERVATION_KEYS",
    "OWN_PIXELS",
    "UrbanHeatExpectations",
    "UrbanHeatLoader",
    "UrbanHeatLoaderParams",
]
