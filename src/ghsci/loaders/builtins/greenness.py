"""GreennessLoader: the annual Sentinel-2 NDVI behind the green-space family.

ADR 0019, reviewed profile. For the project's year the loader takes every
Sentinel-2 L2A scene (Earth Search ``sentinel-2-c1-l2a``) over the acquisition
region with less than ``max_scene_cloud_pct`` scene cloud, masks each scene's
non-clear pixels by its scene classification (``ghsci.imagery.composite.SCL_EXCLUDED``),
and averages every clear NDVI observation per 10 m pixel: the published LPUGS
composite, on the buffered extent so open spaces at the region's edge are seen.

The composite is built in the scenes' own UTM grid (the CRS most of them carry),
so most reads are plain windows, and it is cached by its inputs: the grid, the
recipe and the exact list of scene ids. A new or reprocessed scene therefore
builds a new composite, and the run records which scenes it used.

Observations (coverage-weighted means over valid pixels, exactextract):

- ``open_space``: ``ndvi_mean``; ``ndvi_valid_share`` (the share of the space
  with at least one clear observation), so a space no clear pixel saw is visible
  rather than silently missing; ``ndvi_green``, 1 when ``ndvi_mean`` is at least
  ``ndvi_threshold`` (legacy's LPUGS test), else 0;
- ``grid_cell``: ``ndvi_mean``; ``green_share`` (the share of valid pixels with
  NDVI ≥ ``ndvi_threshold``);
- the unbuffered region: ``green_share``.

No scene, or no clear pixel, is not an error: the loader writes no NDVI
observations and records why in the run's details, and the indicators that need
them are not scheduled.
"""

from __future__ import annotations

import collections
import concurrent.futures as cf
import logging
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from ghsci._abort import raise_if_aborted
from ghsci._hashing import canonical_digest
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import CuratedWriteBatch, ExpectationSet, LoaderContext
from ghsci.storage.interfaces.observation import ObservationWrite

_LOG = logging.getLogger(__name__)

#: Moves every cached composite when the way one is built changes.
RECIPE_VERSION = "1"
#: Scenes read at once. Each holds three bands of the grid in memory.
_READ_THREADS = 6

OBSERVATION_KEYS = ("ndvi_mean", "ndvi_valid_share", "ndvi_green", "green_share")


class GreennessLoaderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    year: int = Field(ge=2017, le=2100)
    """Calendar year of the scenes averaged (Sentinel-2 L2A is global from 2017)."""

    region_record_ref: str = "project_region"
    """The unbuffered region: its ``green_share``."""

    acquisition_region_record_ref: str = "project_region"
    """The region the composite covers (the buffered one when a buffer is set)."""

    stac_url: str = "https://earth-search.aws.element84.com/v1"
    """STAC API serving the scenes."""

    collection: str = "sentinel-2-c1-l2a"
    """Sentinel-2 L2A collection, Collection 1 (reflectance offset applied)."""

    max_scene_cloud_pct: float = Field(default=90.0, ge=0, le=100)
    """Scenes with at least this much cloud over their whole tile are skipped
    (``eo:cloud_cover``; legacy's 90)."""

    ndvi_threshold: float = Field(default=0.2, ge=-1, le=1)
    """NDVI at or above which a pixel counts as green (published 0.2)."""

    resolution_m: float = Field(default=10.0, gt=0)
    """Composite pixel size, in metres of the scenes' UTM grid."""


class GreennessExpectations(ExpectationSet):
    expected_min_observations: int = 0
    """``0``: a year with no clear scene writes none (see the module docstring)."""


def _search(p: GreennessLoaderParams, bbox: tuple[float, ...]) -> list[dict[str, Any]]:
    from ghsci.imagery import stac

    body = {
        "collections": [p.collection],
        "bbox": list(bbox),
        "datetime": f"{p.year}-01-01T00:00:00Z/{p.year + 1}-01-01T00:00:00Z",
        "query": {"eo:cloud_cover": {"lt": p.max_scene_cloud_pct}},
        "limit": 200,
    }
    items = stac.search(f"{p.stac_url.rstrip('/')}/search", body, timeout_s=120)
    return sorted(items, key=lambda item: str(item["id"]))


def _item_crs(item: dict[str, Any]) -> str:
    props = item["properties"]
    return str(props.get("proj:code") or f"EPSG:{props['proj:epsg']}")


def _reflectance(item: dict[str, Any], asset: str, dn: np.ndarray) -> np.ndarray:
    """Digital numbers as reflectance, by the asset's own scale and offset."""
    band = item["assets"][asset].get("raster:bands", [{}])[0]
    return dn * float(band.get("scale", 1e-4)) + float(band.get("offset", 0.0))


def _build_composite(items: list[dict[str, Any]], grid: Any, out: Path) -> int:
    """The annual mean NDVI and the clear-observation count, as a two-band GeoTIFF
    at ``out``; returns how many scenes added a clear pixel."""
    import rasterio

    from ghsci.imagery.composite import (
        MeanComposite,
        clear_pixels,
        normalised_difference,
    )
    from ghsci.imagery.read import read_onto

    def scene(item: dict[str, Any]) -> tuple[np.ndarray, np.ndarray] | None:
        raise_if_aborted()
        assets = item["assets"]
        # nearest (read_onto's default): scene classes must not blend
        clear = clear_pixels(read_onto(assets["scl"]["href"], grid))
        if not clear.any():
            return None
        nir_dn = read_onto(assets["nir"]["href"], grid).astype(np.float64)
        red_dn = read_onto(assets["red"]["href"], grid).astype(np.float64)
        ndvi = normalised_difference(
            _reflectance(item, "nir", nir_dn), _reflectance(item, "red", red_dn)
        )
        return ndvi, clear & (nir_dn > 0) & (red_dn > 0)

    comp = MeanComposite(grid.shape)
    # ponytail: whole-grid reads, ~24 B/px per scene in flight (about 0.7 GB per thread
    # at 3,000 km²); read block-wise if metropolitan regions outgrow the worker.
    with cf.ThreadPoolExecutor(_READ_THREADS) as pool:
        # map keeps the scenes' order, so the float sums are the same every run
        for result in pool.map(scene, items):
            if result is not None:
                comp.add(*result)
    with rasterio.open(out, "w", **grid.profile(2, "float32", np.nan)) as dst:
        dst.write(comp.mean(), 1)
        dst.write(comp.count.astype(np.float32), 2)
    return comp.scenes_used


def _zonal_means(
    composite: Path, geometries: list[Any], threshold: float
) -> dict[str, np.ndarray]:
    """Per geometry (EPSG:4326): coverage-weighted mean NDVI over valid pixels,
    the valid share of its area, and the green share of its valid pixels."""
    import geopandas as gpd
    import rasterio
    from exactextract import exact_extract
    from rasterio.io import MemoryFile

    n = len(geometries)
    if n == 0:
        return {k: np.zeros(0) for k in ("ndvi", "valid", "green")}
    with rasterio.open(composite) as src:
        ndvi = src.read(1)
        profile = src.profile | {"count": 3, "nodata": np.nan}
        crs = src.crs
    valid = np.isfinite(ndvi)
    green = np.where(valid, (ndvi >= threshold).astype(np.float32), np.nan)
    with MemoryFile() as mem:
        with mem.open(**profile) as stack:
            # band 2 has no nodata cell: its mean is the valid share of the area
            stack.write(np.stack([ndvi, valid.astype(np.float32), green]))
        with mem.open() as stack:
            frame = exact_extract(
                stack,
                gpd.GeoDataFrame(
                    {"i": range(n)}, geometry=geometries, crs="EPSG:4326"
                ).to_crs(crs),
                ["mean"],
                include_cols=["i"],
                output="pandas",
            )
    if list(frame["i"]) != list(range(n)):
        raise AssertionError("exactextract returned geometries out of input order")
    return {
        "ndvi": frame["band_1_mean"].to_numpy(float),
        "valid": frame["band_2_mean"].to_numpy(float),
        "green": frame["band_3_mean"].to_numpy(float),
    }


@source_loader(
    provider="derived",
    integration_role="greenness",
    upstream_loaders=["region", "raster_grid", "open_space"],
    transformation_steps=["derive"],
    standardized_contract="raster_v1",
    produces_observation_keys=list(OBSERVATION_KEYS),
    parameters=GreennessLoaderParams,
    expectation_set=GreennessExpectations,
)
class GreennessLoader:
    """Annual Sentinel-2 NDVI as observations on open spaces, grid cells and the
    region (see the module docstring)."""

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        from rasterio.warp import transform_bounds

        from ghsci.imagery.read import Grid
        from ghsci.loaders import _artifact_cache as ac

        p = GreennessLoaderParams.model_validate(ctx.params)
        region_result: LoaderRunResult = upstreams["region"]
        region = _upstreams.region_feature(
            region_result, p.region_record_ref, loader_name="GreennessLoader"
        )
        acquisition = _upstreams.region_polygon(
            region_result,
            p.acquisition_region_record_ref,
            loader_name="GreennessLoader",
        )
        items = _search(p, acquisition.bounds)
        details: dict[str, Any] = {
            "stac_url": p.stac_url,
            "collection": p.collection,
            "year": p.year,
            "recipe_version": RECIPE_VERSION,
            "scenes_found": len(items),
        }
        if not items:
            _LOG.warning("greenness: no Sentinel-2 scene for %s", p.year)
            return CuratedWriteBatch(details_json=details | {"outcome": "no_scenes"})

        crs = collections.Counter(_item_crs(i) for i in items).most_common(1)[0][0]
        grid = Grid.covering(
            crs, transform_bounds("EPSG:4326", crs, *acquisition.bounds), p.resolution_m
        )
        scene_ids = [str(i["id"]) for i in items]
        key = canonical_digest(
            {"recipe": RECIPE_VERSION, "grid": grid.__dict__, "scenes": scene_ids}
        )
        used: list[int] = []

        def build(staging: Path) -> None:
            used.append(_build_composite(items, grid, staging / "ndvi.tif"))

        cached = ac.get_or_build_cached(
            ctx,
            ac.durable_base(ctx, "greenness", tier=2) / key[:16],
            ["ndvi.tif"],
            build,
            artifact_key=key,
            artifact_kind="sentinel2_annual_ndvi",
            producer="ghsci.loaders.greenness",
            producer_version=RECIPE_VERSION,
            input_manifest={"scene_ids": scene_ids, "grid": grid.__dict__},
            force=ctx.force_refresh,
        )
        composite = cached.root_path / "ndvi.tif"
        details |= {
            "crs": crs,
            "resolution_m": p.resolution_m,
            "scene_ids": scene_ids,
            "composite_cache": cached.outcome,
            **({"scenes_with_clear_pixels": used[0]} if used else {}),
        }

        spaces = [
            f
            for f in upstreams["open_space"].applied.get("features", [])
            if f.type_slug == "open_space"
        ]
        cells = [
            f
            for f in upstreams["raster_grid"].applied.get("features", [])
            if f.type_slug == "grid_cell"
        ]
        targets = [*spaces, *cells, region]
        stats = _zonal_means(
            composite,
            [_upstreams.decode_wkb_hex(f.geometry_wkb_hex) for f in targets],
            p.ndvi_threshold,
        )
        details["clear_observations_median"] = _clear_median(composite)
        if not np.isfinite(stats["ndvi"]).any():
            _LOG.warning("greenness: no clear pixel over the region in %s", p.year)
            return CuratedWriteBatch(
                details_json=details | {"outcome": "no_clear_pixel"}
            )

        def obs(
            feature: Any, attribute: str, value: float, unit: str
        ) -> ObservationWrite:
            finite = bool(np.isfinite(value))
            return ObservationWrite(
                feature_id=feature.id,
                source_id=ctx.source_id,
                ingestion_run_id=ctx.ingestion_run_id,
                attribute_key=attribute,
                value_type="numeric",
                value_numeric=float(value) if finite else None,
                quality_flag="ok" if finite else "null",
                unit=unit,
                valid_from=ctx.started_at,
                lineage_json={"year": p.year, "composite": key[:16]},
            )

        out: list[ObservationWrite] = []
        for i, f in enumerate(targets):
            ndvi, valid, green = (stats[k][i] for k in ("ndvi", "valid", "green"))
            if f.type_slug == "open_space":
                is_green = (
                    float(ndvi >= p.ndvi_threshold) if np.isfinite(ndvi) else ndvi
                )
                out += [
                    obs(f, "ndvi_mean", ndvi, "NDVI"),
                    obs(f, "ndvi_valid_share", valid, "fraction"),
                    obs(f, "ndvi_green", is_green, "flag"),
                ]
            elif f.type_slug == "grid_cell":
                out += [
                    obs(f, "ndvi_mean", ndvi, "NDVI"),
                    obs(f, "green_share", green, "fraction"),
                ]
            else:
                out.append(obs(f, "green_share", green, "fraction"))
        return CuratedWriteBatch(
            observations=out, details_json=details | {"outcome": "ok"}
        )


def _clear_median(composite: Path) -> float | None:
    """Median clear observations per pixel that has any (a cloudiness diagnostic)."""
    import rasterio

    with rasterio.open(composite) as src:
        count = src.read(2)
    seen = count[count > 0]
    return float(np.median(seen)) if seen.size else None


__all__ = [
    "OBSERVATION_KEYS",
    "GreennessExpectations",
    "GreennessLoader",
    "GreennessLoaderParams",
]
