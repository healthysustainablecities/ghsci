"""UrbanHeatLoader: the satellite and population inputs of the heat vulnerability index.

ADR 0019, reviewed profile, part 1. The loader finds the region's hot season
(``ghsci.imagery.chelsa``; or four months the project fixes) and takes the last one that
has ended in the project's year. Over the acquisition region it composites:

- every Tier 1 Landsat 8 and 9 surface-temperature scene of the season, as land surface
  temperature and surface-reflectance albedo (``ghsci.imagery.landsat``);
- every Sentinel-2 L2A scene of the season under ``max_scene_cloud_pct``, as NDVI and NDBI,
  with water masked as well as cloud, so that water does not score as sensitive.

Each composite is cached by its grid and exact list of scene ids, so a new or reprocessed
scene builds a new composite, and the run records which scenes it used.

Each layer is then averaged over the squares of a ``scale_m`` lattice on multiples of
``scale_m`` in the project's metric CRS, which is the published 1 km scale and shares the
corners of a legacy grid. Population density is the project's own ``population_total``
over the same squares. A project grid cell takes the coverage-weighted mean of the squares
it touches (exactextract), so the published scale holds on any project grid.

Observations:

- ``grid_cell``: ``lst_c``, ``albedo``, ``ndvi_hot``, ``ndbi``, ``pop_density``;
- the unbuffered region: ``hot_season_start`` and ``hot_season_end``, ISO dates, the end
  being the day after the season.

A sensor with no scene or no clear pixel writes none of its keys and records why in the
run's details, and the indicators that need them are not scheduled.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from ghsci._hashing import canonical_digest
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, ExpectationSet, LoaderContext
from ghsci.storage.interfaces.observation import ObservationWrite

_LOG = logging.getLogger(__name__)

#: Moves every cached composite when the way one is built changes.
RECIPE_VERSION = "1"

#: The layers of each composite, and their units.
_LANDSAT_LAYERS = {"lst_c": "degC", "albedo": "fraction"}
_SENTINEL2_LAYERS = {"ndvi_hot": "NDVI", "ndbi": "NDBI"}
_DENSITY_KEY = "pop_density"
_SEASON_KEYS = ("hot_season_start", "hot_season_end")

OBSERVATION_KEYS = (*_LANDSAT_LAYERS, *_SENTINEL2_LAYERS, _DENSITY_KEY, *_SEASON_KEYS)

_SENTINEL2_RES_M = 10.0
_LANDSAT_RES_M = 30.0
#: Scene classification 6: water is masked here, not only cloud.
_SCL_WATER = 6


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
    each cell counted in the square under its centre."""
    import shapely

    from ghsci.spatial.geo import reproject_coordinates

    population = {
        o.feature_id: float(o.value_numeric)
        for o in grid_result.applied.get("observations", [])
        if o.attribute_key == "population_total" and o.value_numeric is not None
    }
    density = np.zeros(lattice.shape)
    if not cells:
        return density
    centres = shapely.centroid(geometries)
    x, y = reproject_coordinates(
        shapely.get_x(centres),
        shapely.get_y(centres),
        src_crs="EPSG:4326",
        dst_crs=lattice.crs,
    )
    col = ((x - lattice.west) // lattice.res).astype(np.int64)
    row = ((lattice.north - y) // lattice.res).astype(np.int64)
    inside = (0 <= row) & (row < lattice.height) & (0 <= col) & (col < lattice.width)
    people = np.array([population.get(cell.id, 0.0) for cell in cells])
    np.add.at(density, (row[inside], col[inside]), people[inside])
    return np.asarray(density / (lattice.res / 1000) ** 2)


@source_loader(
    provider="derived",
    integration_role="urban_heat",
    upstream_loaders=["region", "raster_grid"],
    transformation_steps=["derive"],
    standardized_contract="raster_v1",
    produces_observation_keys=list(OBSERVATION_KEYS),
    parameters=UrbanHeatLoaderParams,
    expectation_set=UrbanHeatExpectations,
)
class UrbanHeatLoader:
    """The heat index's satellite and population inputs as observations on grid cells
    and the region (see the module docstring)."""

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        from rasterio.warp import transform_bounds

        from ghsci.imagery import chelsa, landsat, sentinel2
        from ghsci.imagery.composite import SCL_EXCLUDED, build_composite
        from ghsci.imagery.read import Grid
        from ghsci.imagery.zonal import band_means, block_means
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
        details: dict[str, Any] = {"recipe_version": RECIPE_VERSION, "season": p.season}
        start_month = p.season_start_month
        if p.season == "chelsa_tasmax":
            monthly = chelsa.monthly_tasmax(
                _upstreams.decode_wkb_hex(region.geometry_wkb_hex)
            )
            start_month = chelsa.hottest_start_month(monthly)
            details["monthly_tasmax"] = monthly
        start, end = chelsa.season_window(start_month, p.year, ctx.started_at.date())
        details["hot_season"] = [start.isoformat(), end.isoformat()]
        # the composites share the lattice's CRS: an average across CRSs takes each
        # square's bounding box in the source, a wider area wherever the two are rotated
        metric_crs = resolve_metric_crs(acquisition, p.metric_crs)
        bounds = transform_bounds("EPSG:4326", metric_crs, *acquisition.bounds)
        lattice = Grid.covering(metric_crs, bounds, p.scale_m)
        details |= {"metric_crs": metric_crs, "scale_m": p.scale_m}

        def composite(
            name: str, items: list[dict[str, Any]], res: float, reader: Any
        ) -> list[np.ndarray]:
            """The two layers of a sensor on the lattice, NaN with no scene."""
            details[f"{name}_scene_ids"] = [str(i["id"]) for i in items]
            if not items:
                _LOG.warning("urban_heat: no %s scene for %s to %s", name, start, end)
                return [np.full(lattice.shape, np.nan, np.float32)] * 2
            grid = Grid.covering(metric_crs, bounds, res)
            scene_ids = details[f"{name}_scene_ids"]
            key = canonical_digest(
                {
                    "recipe": RECIPE_VERSION,
                    "sensor": name,
                    "grid": grid.__dict__,
                    "scenes": scene_ids,
                }
            )
            used: list[int] = []

            def build(staging: Path) -> None:
                used.append(
                    build_composite(
                        items, grid, reader(grid), staging / f"{name}.tif", layers=2
                    )
                )

            cached = ac.get_or_build_cached(
                ctx,
                ac.durable_base(ctx, "urban_heat", tier=2) / key[:16],
                [f"{name}.tif"],
                build,
                artifact_key=key,
                artifact_kind=f"{name}_hot_season_composite",
                producer="ghsci.loaders.urban_heat",
                producer_version=RECIPE_VERSION,
                input_manifest={"scene_ids": scene_ids, "grid": grid.__dict__},
                force=ctx.force_refresh,
            )
            details[f"{name}_composite_cache"] = cached.outcome
            if used:
                details[f"{name}_scenes_with_clear_pixels"] = used[0]
            return block_means(cached.root_path / f"{name}.tif", 2, lattice)

        window = (acquisition.bounds, start.isoformat(), end.isoformat())
        thermal = composite(
            "landsat", landsat.search(*window), _LANDSAT_RES_M, landsat.scene_reader
        )
        indices = composite(
            "sentinel2",
            sentinel2.search(
                p.sentinel2_stac_url,
                p.sentinel2_collection,
                *window,
                p.max_scene_cloud_pct,
            ),
            _SENTINEL2_RES_M,
            lambda grid: sentinel2.index_scene(
                grid,
                [("nir", "red"), ("swir16", "nir")],
                SCL_EXCLUDED | {_SCL_WATER},
            ),
        )

        cells = [
            f
            for f in upstreams["raster_grid"].applied.get("features", [])
            if f.type_slug == "grid_cell"
        ]
        geometries = [_upstreams.decode_wkb_hex(f.geometry_wkb_hex) for f in cells]
        density = _density(upstreams["raster_grid"], cells, geometries, lattice)
        keys = {**_LANDSAT_LAYERS, **_SENTINEL2_LAYERS, _DENSITY_KEY: "people/km2"}
        stats = band_means(
            np.stack([*thermal, *indices, density.astype(np.float32)]),
            lattice.profile(len(keys), "float32", np.nan),
            geometries,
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
            obs(region, key, value_type="text", value_text=day.isoformat())
            for key, day in zip(_SEASON_KEYS, (start, end), strict=True)
        ]
        written = []
        for column, (key, unit) in enumerate(keys.items()):
            values = stats[:, column]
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
        return CuratedWriteBatch(
            observations=out, details_json=details | {"keys_written": written}
        )


__all__ = [
    "OBSERVATION_KEYS",
    "UrbanHeatExpectations",
    "UrbanHeatLoader",
    "UrbanHeatLoaderParams",
]
