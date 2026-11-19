"""UrbanHeatLoader: the satellite and population inputs of the heat vulnerability index.

ADR 0019, reviewed profile. The loader finds the region's hot season
(``ghsci.imagery.chelsa``; or four months the project fixes) and takes the last one that
has ended in the project's year. Over the acquisition region it composites:

- every Tier 1 Landsat 8 and 9 surface-temperature scene of the season, as land surface
  temperature and surface-reflectance albedo, on the scenes' own 30 m pixels
  (``ghsci.imagery.landsat``);
- every Sentinel-2 L2A scene of the season under ``max_scene_cloud_pct``, as NDVI and NDBI
  from the 40 m averages each file keeps, on the tiles' own pixels, with water masked as
  well as cloud, so that water does not score as sensitive. A pixel counts once per
  satellite pass, and only when every classification pixel under it is clear
  (``ghsci.imagery.sentinel2.index_pass_on_tiles``, the green index's read).

Nothing is warped remotely, and every block read goes through the shared image block store
(``ghsci.imagery.read.block_store``): the red, near-infrared and classification blocks are
the green index's, and a second project, a repair or a rebuilt composite downloads none.

Each composite is cached by its grid and exact list of scene ids, so a new or reprocessed
scene builds a new composite, and the run records which scenes it used.

The season and both scene lists are also the loader's source
(``resolve_source_with_context``), asked for on every apply and in the reuse key. So an
identical re-apply writes nothing and reads no pixel, and a new scene or a season that has
since ended still re-derives.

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

A sensor with no scene or no clear pixel, a region WorldPop does not cover, or a
deployment without its GRDI copy writes none of those keys, retires what an earlier run
wrote for them, and records why in the run's details, and the indicators that need them
are not scheduled.

The loader is optional, because a run of every project reads public services. If a
catalogue, the climate or the images cannot be reached, the step fails, the phase
succeeds with a warning, what an earlier run wrote stays current, and the next run tries
again.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from ghsci._hashing import canonical_digest, tagged_digest
from ghsci.domain import SourceUpdateMode
from ghsci.loaders.builtins import _age_structure, _grdi, _upstreams
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
    ResolvedSource,
)
from ghsci.storage.interfaces.loader_manifest import RequiredArtifact
from ghsci.storage.interfaces.observation import ObservationWrite

_LOG = logging.getLogger(__name__)

#: Moves every cached composite when the way one is built changes.
RECIPE_VERSION = "3"

#: The layers of each composite, and their units.
_LANDSAT_LAYERS = {"lst_c": "degC", "albedo": "fraction"}
_SENTINEL2_LAYERS = {"ndvi_hot": "NDVI", "ndbi": "NDBI"}
_DENSITY_KEY = "pop_density"
_LAND_SHARE_KEY = "heat_land_share"
_LCZ_KEY = "lcz_rank"
_VULNERABLE_KEY, _DEPENDENCY_KEY = "popv_pct", "cdr"
_SEASON_KEYS = ("hot_season_start", "hot_season_end")

_CELL_KEYS = (
    *_LANDSAT_LAYERS,
    *_SENTINEL2_LAYERS,
    _DENSITY_KEY,
    _LAND_SHARE_KEY,
    _LCZ_KEY,
    _VULNERABLE_KEY,
    _DEPENDENCY_KEY,
    *_grdi.LAYERS,
)
OBSERVATION_KEYS = (*_CELL_KEYS, *_SEASON_KEYS)

#: The pixels Sentinel-2 is read at: the average each file keeps, the green index's
#: (ADR 0019). Not a setting.
_SENTINEL2_RES_M = 40.0
#: Scene classification 6: water is masked here, not only cloud.
_SCL_WATER = 6
#: Land is seen at least this share of how often the region's most-seen pixels are, the
#: top 5 % of them, a pass counting once: at most 1.5 times a typical pixel. Over seven
#: cities 0.25 moves a temperature range under 0.1 °C but takes mostly land squares out
#: of the range in cities 0.1 leaves alone (METHODOLOGY_DECISIONS.md, the heat scale).
_LAND_SEEN_SHARE = 0.1
_MOST_SEEN_PERCENTILE = 95
#: Sentinel-2 composites: band 3 counts the clear readings of band 1.
_READINGS_BAND = 3


class UrbanHeatLoaderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    year: int = Field(ge=2017, le=2100)
    """The hot season's year; the last season that has ended is used."""

    season: Literal["chelsa_tasmax", "fixed"] = "chelsa_tasmax"
    """How the hot season is found."""

    season_start_month: int = Field(default=6, ge=1, le=12)
    """``fixed``: the first of the season's four months."""

    scale_m: float = Field(default=1000.0, gt=0)
    """Side of the squares each layer is averaged over (published 1000)."""

    metric_crs: str | None = None
    """The CRS of those squares (empty: the local UTM zone)."""

    region_record_ref: str = "project_region"
    """The unbuffered region: the hot season's extent, and its observations."""

    acquisition_region_record_ref: str = "project_region"
    """The region the composites cover (the buffered one when a buffer is set)."""

    acquisition_bounds: tuple[float, float, float, float] | None = None
    """Injected by ``resolve_runtime_params``: that region's bounds (EPSG:4326), which
    the scene searches need before the reuse key, and which no setting knows."""

    monthly_tasmax: list[float] | None = None
    """Injected by ``resolve_runtime_params`` under ``chelsa_tasmax``: the region's twelve
    monthly means, which the season needs before the reuse key."""

    sentinel2_stac_url: str = "https://earth-search.aws.element84.com/v1"
    """STAC API serving the Sentinel-2 scenes."""

    sentinel2_collection: str = "sentinel-2-c1-l2a"
    """Sentinel-2 L2A collection, Collection 1 (reflectance offset applied)."""

    max_scene_cloud_pct: float = Field(default=90.0, ge=0, le=100)
    """Sentinel-2 scenes with at least this much cloud over their whole tile are
    skipped (``eo:cloud_cover``)."""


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


def _land(sentinel2: Path) -> tuple[np.ndarray, dict[str, Any]]:
    """The pixels of a Sentinel-2 composite that are land, 1 or 0, and their profile."""
    import rasterio

    with rasterio.open(sentinel2) as src:
        readings = src.read(_READINGS_BAND)
        seen = readings[readings > 0]
        usual = np.percentile(seen, _MOST_SEEN_PERCENTILE) if seen.size else np.inf
        land = (readings >= _LAND_SEEN_SHARE * usual).astype(np.float32)
        return land, dict(src.profile)


def _land_means(
    composite: Path, land: tuple[np.ndarray, dict[str, Any]], lattice: Any
) -> list[np.ndarray]:
    """The two layers of a composite on the lattice, from its land pixels alone."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    mask, profile = land
    with rasterio.open(composite) as src:
        on_pixels = np.zeros(src.shape, np.float32)
        reproject(
            mask,
            on_pixels,
            src_transform=profile["transform"],
            src_crs=profile["crs"],
            dst_transform=src.transform,
            dst_crs=src.crs,
            resampling=Resampling.average,
        )
        return [
            _block_mean(
                np.where(on_pixels >= 0.5, src.read(band), np.nan),
                dict(src.profile),
                lattice,
            )
            for band in (1, 2)
        ]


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


def _scene_source(p: UrbanHeatLoaderParams, today: date) -> ResolvedSource:
    """The season that has ended by ``today``, its scenes and whether this deployment
    holds GRDI: read by the reuse key, so that a copy put there later is seen, and by
    ``derive``."""
    from ghsci.imagery import chelsa, landsat, sentinel2

    if p.acquisition_bounds is None:
        raise ValueError("UrbanHeatLoader: resolve_runtime_params must run first")
    start_month = p.season_start_month
    if p.monthly_tasmax is not None:
        start_month = chelsa.hottest_start_month(p.monthly_tasmax)
    first, after = chelsa.season_window(start_month, p.year, today)
    start, end = first.isoformat(), after.isoformat()
    landsat_items = landsat.search(p.acquisition_bounds, start, end)
    sentinel2_items = sentinel2.search(
        p.sentinel2_stac_url,
        p.sentinel2_collection,
        p.acquisition_bounds,
        start,
        end,
        p.max_scene_cloud_pct,
    )
    grdi_missing = _grdi.missing_files(_grdi.directory())
    return ResolvedSource(
        source_key=f"urban_heat/{p.year}",
        provider="stac",
        source_uri=p.sentinel2_stac_url,
        identity_sha256=tagged_digest(
            "hot_season_scenes",
            [start, end],
            [str(i["id"]) for i in landsat_items],
            [str(i["id"]) for i in sentinel2_items],
            grdi_missing,
        ),
        resolved_at=datetime.now(UTC),
        metadata={
            "hot_season": [start, end],
            "monthly_tasmax": p.monthly_tasmax,
            "landsat": landsat_items,
            "sentinel2": sentinel2_items,
            "grdi_missing": grdi_missing,
        },
    )


@source_loader(
    provider="derived",
    integration_role="urban_heat",
    upstream_loaders=["region", "raster_grid"],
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
        from ghsci.imagery import chelsa

        p = UrbanHeatLoaderParams.model_validate(params)
        region_result: LoaderRunResult = upstreams["region"]
        acquisition = _upstreams.region_polygon(
            region_result,
            p.acquisition_region_record_ref,
            loader_name="UrbanHeatLoader",
        )
        resolved: dict[str, Any] = {"acquisition_bounds": acquisition.bounds}
        if p.season == "chelsa_tasmax":
            region = _upstreams.region_feature(
                region_result, p.region_record_ref, loader_name="UrbanHeatLoader"
            )
            resolved["monthly_tasmax"] = chelsa.monthly_tasmax(
                _upstreams.decode_wkb_hex(region.geometry_wkb_hex)
            )
        return params | resolved

    @classmethod
    def resolve_source_with_context(
        cls,
        params: dict[str, Any],
        *,
        cache_catalog_path: Path | None,
        cache_enabled: bool,
        source_update_mode: SourceUpdateMode,
    ) -> ResolvedSource:
        """The season and its scenes, searched whatever ``source_update_mode`` says:
        reuse skips ``derive``, so lists read only there could never move the key, and
        a new scene would go unseen."""
        p = UrbanHeatLoaderParams.model_validate(params)
        return _scene_source(p, datetime.now(UTC).date())

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        from rasterio.warp import transform_bounds

        from ghsci.imagery import landsat, lcz, sentinel2
        from ghsci.imagery.composite import DEFAULT_READS, SCL_EXCLUDED, build_composite
        from ghsci.imagery.read import Grid, block_store
        from ghsci.imagery.zonal import block_means, squares_to_cells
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
        # The runner always supplies it; a direct caller resolves it here.
        source = ctx.resolved_source or _scene_source(
            UrbanHeatLoaderParams.model_validate(
                self.resolve_runtime_params(ctx.params, upstreams)
            ),
            ctx.started_at.date(),
        )
        start, end = source.metadata["hot_season"]
        details: dict[str, Any] = {
            "recipe_version": RECIPE_VERSION,
            "season": p.season,
            "hot_season": [start, end],
            "monthly_tasmax": source.metadata["monthly_tasmax"],
        }
        # the squares: fixed by the region, so a change in the scene mix cannot move them
        metric_crs = resolve_metric_crs(acquisition, p.metric_crs)
        bounds = transform_bounds("EPSG:4326", metric_crs, *acquisition.bounds)
        lattice = Grid.covering(metric_crs, bounds, p.scale_m)
        details |= {
            "metric_crs": metric_crs,
            "scale_m": p.scale_m,
            "sentinel2_resolution_m": _SENTINEL2_RES_M,
        }

        kept: list[RequiredArtifact] = []

        def cached(
            name: str,
            kind: str,
            grid: Grid,
            inputs: dict[str, Any],
            build: Callable[[Path], None],
            *,
            force: bool,
        ) -> ac.CacheBuildResult:
            """``<name>.tif`` on ``grid``, built once for ``inputs``; again with
            ``force``."""
            key = canonical_digest(
                {
                    "recipe": RECIPE_VERSION,
                    "sensor": name,
                    "grid": grid.__dict__,
                    **inputs,
                }
            )
            artifact = ac.get_or_build_cached(
                ctx,
                ac.durable_base(ctx, "urban_heat", tier=2) / key[:16],
                [f"{name}.tif"],
                build,
                artifact_key=key,
                artifact_kind=kind,
                producer="ghsci.loaders.urban_heat",
                producer_version=RECIPE_VERSION,
                input_manifest=inputs | {"grid": grid.__dict__},
                force=force,
            )
            # a reused run never opens it: declared, it survives the run's pruning
            kept.append(ac.required_artifact(artifact, [f"{name}.tif"]))
            return artifact

        def composite(
            name: str,
            items: list[dict[str, Any]],
            covering: Callable[[list[dict[str, Any]]], Grid],
            reader: Callable[[Grid], Any],
            observations: list[Any] | None = None,
            reads: int = DEFAULT_READS,
        ) -> Path | None:
            """A sensor's composite on the grid ``covering`` gives its scenes, ``None``
            with no scene. ``observations`` are what ``reader`` takes, when that is not
            ``items``."""
            details[f"{name}_scene_ids"] = [str(i["id"]) for i in items]
            if not items:
                _LOG.warning("urban_heat: no %s scene for %s to %s", name, start, end)
                return None
            grid = covering(items)
            used: list[int] = []

            def build(staging: Path) -> None:
                used.append(
                    build_composite(
                        observations or items,
                        grid,
                        reader(grid),
                        staging / f"{name}.tif",
                        layers=2,
                        reads=reads,
                    )
                )

            artifact = cached(
                name,
                f"{name}_hot_season_composite",
                grid,
                {"scenes": details[f"{name}_scene_ids"]},
                build,
                # an output: a repair builds it again, from the block store
                force=ctx.force_refresh,
            )
            details[f"{name}_composite_cache"] = artifact.outcome
            if used:
                details[f"{name}_scenes_with_clear_pixels"] = used[0]
            return Path(artifact.root_path) / f"{name}.tif"

        # each sensor on its scenes' own pixels, every block through the one store
        with block_store(ctx) as blocks:
            landsat_tif = composite(
                "landsat",
                source.metadata["landsat"],
                lambda items: landsat.covering_grid(items, acquisition.bounds),
                lambda grid: landsat.scene_reader(grid, blocks=blocks),
            )
            sentinel2_tif = composite(
                "sentinel2",
                source.metadata["sentinel2"],
                lambda items: sentinel2.covering_grid(
                    items, acquisition.bounds, _SENTINEL2_RES_M
                ),
                lambda grid: sentinel2.index_pass_on_tiles(
                    grid,
                    [("nir", "red"), ("swir16", "nir")],
                    SCL_EXCLUDED | {_SCL_WATER},
                    blocks=blocks,
                ),
                sentinel2.passes(source.metadata["sentinel2"]),
                sentinel2.MAX_READS,
            )

        cells = [
            f
            for f in upstreams["raster_grid"].applied.get("features", [])
            if f.type_slug == "grid_cell"
        ]
        geometries = [_upstreams.decode_wkb_hex(f.geometry_wkb_hex) for f in cells]
        density = _density(upstreams["raster_grid"], cells, geometries, lattice)
        empty = np.full(lattice.shape, np.nan)
        thermal, indices, land_share = [empty, empty], [empty, empty], empty
        if sentinel2_tif is None:
            if landsat_tif is not None:
                thermal = block_means(landsat_tif, 2, lattice)
        else:
            land = _land(sentinel2_tif)
            land_share = _block_mean(*land, lattice)
            indices = _land_means(sentinel2_tif, land, lattice)
            if landsat_tif is not None:
                thermal = _land_means(landsat_tif, land, lattice)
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

        zones = cached(
            "lcz",
            "lcz_zones",
            lattice,
            {"source": lcz.URL, "pixels": "native"},
            lambda staging: lcz.clip(lattice, staging / "lcz.tif"),
            # a source, as an image block is: only fresh sources read the map again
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
            required_artifacts=kept,
        )


__all__ = [
    "OBSERVATION_KEYS",
    "UrbanHeatExpectations",
    "UrbanHeatLoader",
    "UrbanHeatLoaderParams",
]
