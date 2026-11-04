"""GreennessLoader: the annual Sentinel-2 NDVI behind the green-space family.

ADR 0019. Two profiles build the composite, chosen by ``method``. ``legacy_ee`` is
legacy's own raster, defects included: see ``ghsci.imagery.legacy_ee``, which also
gives its grid, extent and zonal means. The rest of this docstring is ``reviewed``,
the default.

For the project's year the loader takes every Sentinel-2 L2A scene (Earth Search
``sentinel-2-c1-l2a``) over the acquisition region with less than
``max_scene_cloud_pct`` scene cloud, masks each scene's non-clear pixels by its scene
classification (``ghsci.imagery.composite.SCL_EXCLUDED``), and averages every clear
NDVI observation per 10 m pixel: the published LPUGS composite, on the buffered extent
so open spaces at the region's edge are seen.

The composite is built in the scenes' own UTM grid (the CRS most of them carry),
so most reads are plain windows, and it is cached by its inputs: the grid, the
recipe and the exact list of scene ids. A new or reprocessed scene therefore
builds a new composite, and the run records which scenes it used.

The scene list is also the loader's source (``resolve_source_with_context``), asked
of the STAC API on every apply and in the reuse key. So an identical re-apply writes
nothing and reads no pixel, and a new scene still re-derives.

Observations (coverage-weighted means over valid pixels, exactextract):

- ``open_space``: ``ndvi_mean``; ``ndvi_valid_share`` (the share of the space
  with at least one clear observation), so a space no clear pixel saw is visible
  rather than silently missing; ``ndvi_green``, 1 when ``ndvi_mean`` is at least
  ``ndvi_threshold`` (legacy's LPUGS test), else 0;
- ``grid_cell``: ``ndvi_mean``; ``green_share`` (the share of valid pixels with
  NDVI ≥ ``ndvi_threshold``);
- the unbuffered region: ``green_share``.

No scene, or no clear pixel, is not an error: the loader writes no NDVI
observations, retires what an earlier run wrote, and records why in the run's
details, and the indicators that need them are not scheduled.
"""

from __future__ import annotations

import collections
import concurrent.futures as cf
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from ghsci._abort import raise_if_aborted
from ghsci._hashing import canonical_digest, tagged_digest
from ghsci.domain import SourceUpdateMode
from ghsci.loaders.builtins import _upstreams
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

#: Moves every cached composite when the way one is built changes.
RECIPE_VERSION = "1"
#: Scenes read at once. Each holds three bands of the grid in memory.
_READ_THREADS = 6

#: Every ``(feature type, attribute key)`` the loader writes.
OBSERVATION_SCOPES = (
    ("open_space", "ndvi_mean"),
    ("open_space", "ndvi_valid_share"),
    ("open_space", "ndvi_green"),
    ("grid_cell", "ndvi_mean"),
    ("grid_cell", "green_share"),
    ("region", "green_share"),
)
OBSERVATION_KEYS = tuple(dict.fromkeys(key for _, key in OBSERVATION_SCOPES))


class GreennessLoaderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    method: Literal["reviewed", "legacy_ee"] = "reviewed"
    """The profile that builds the composite (ADR 0019)."""

    metric_crs: str | None = None
    """``legacy_ee``: the CRS of the 50 m grid (empty: the local UTM zone)."""

    year: int = Field(ge=2017, le=2100)
    """Calendar year of the scenes averaged (Sentinel-2 L2A is global from 2017)."""

    region_record_ref: str = "project_region"
    """The unbuffered region: its ``green_share``."""

    acquisition_region_record_ref: str = "project_region"
    """The region the composite covers (the buffered one when a buffer is set)."""

    acquisition_bounds: tuple[float, float, float, float] | None = None
    """Injected by ``resolve_runtime_params``: that region's bounds (EPSG:4326), which
    the scene search needs before the reuse key, and which no setting knows."""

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
    """``reviewed``: composite pixel size, in metres of the scenes' UTM grid."""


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


def _scene_source(p: GreennessLoaderParams, bbox: tuple[float, ...]) -> ResolvedSource:
    """The year's scenes over ``bbox``: one search, read by the reuse key (their ids)
    and by ``derive`` (the items)."""
    items = _search(p, bbox)
    return ResolvedSource(
        source_key=f"{p.collection}/{p.year}",
        provider="stac",
        source_uri=p.stac_url,
        identity_sha256=tagged_digest("stac_scenes", [str(i["id"]) for i in items]),
        resolved_at=datetime.now(UTC),
        metadata={"items": items},
    )


def _reviewed_scene(
    grid: Any,
) -> Callable[[dict[str, Any]], tuple[np.ndarray, np.ndarray] | None]:
    """A function from a scene to its NDVI on ``grid`` and its usable pixels."""
    from ghsci.imagery.composite import (
        clear_pixels,
        normalised_difference,
        reflectance,
    )
    from ghsci.imagery.read import read_onto

    def scene(item: dict[str, Any]) -> tuple[np.ndarray, np.ndarray] | None:
        assets = item["assets"]
        # nearest (read_onto's default): scene classes must not blend
        clear = clear_pixels(read_onto(assets["scl"]["href"], grid))
        if not clear.any():
            return None
        nir_dn = read_onto(assets["nir"]["href"], grid).astype(np.float64)
        red_dn = read_onto(assets["red"]["href"], grid).astype(np.float64)
        ndvi = normalised_difference(
            reflectance(item, "nir", nir_dn), reflectance(item, "red", red_dn)
        )
        return ndvi, clear & (nir_dn > 0) & (red_dn > 0)

    return scene


def _build_composite(
    items: list[dict[str, Any]],
    grid: Any,
    scene: Callable[[dict[str, Any]], tuple[np.ndarray, np.ndarray] | None],
    out: Path,
    extent: np.ndarray | None = None,
) -> int:
    """The annual mean NDVI and the clear-observation count, within ``extent`` when
    given, as a two-band GeoTIFF at ``out``; returns how many scenes added a clear
    pixel."""
    import rasterio

    from ghsci.imagery.composite import MeanComposite

    def checked(item: dict[str, Any]) -> tuple[np.ndarray, np.ndarray] | None:
        raise_if_aborted()
        return scene(item)

    comp = MeanComposite(grid.shape)
    # ponytail: whole-grid reads, ~24 B/px per scene in flight (about 0.7 GB per thread
    # at 3,000 km²); read block-wise if metropolitan regions outgrow the worker.
    with cf.ThreadPoolExecutor(_READ_THREADS) as pool:
        # map keeps the scenes' order, so the float sums are the same every run
        for result in pool.map(checked, items):
            if result is not None:
                comp.add(*result)
    mean, count = comp.mean(), comp.count.astype(np.float32)
    if extent is not None:
        mean, count = np.where(extent, mean, np.nan), np.where(extent, count, 0)
    with rasterio.open(out, "w", **grid.profile(2, "float32", np.nan)) as dst:
        dst.write(mean, 1)
        dst.write(count, 2)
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

    @classmethod
    def resolve_runtime_params(
        cls,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        p = GreennessLoaderParams.model_validate(params)
        acquisition = _upstreams.region_polygon(
            upstreams["region"],
            p.acquisition_region_record_ref,
            loader_name="GreennessLoader",
        )
        return params | {"acquisition_bounds": acquisition.bounds}

    @classmethod
    def resolve_source_with_context(
        cls,
        params: dict[str, Any],
        *,
        cache_catalog_path: Path | None,
        cache_enabled: bool,
        source_update_mode: SourceUpdateMode,
    ) -> ResolvedSource:
        """The scene list, searched whatever ``source_update_mode`` says: reuse
        skips ``derive``, so a list read only there could never move the key, and
        a new scene would go unseen."""
        p = GreennessLoaderParams.model_validate(params)
        if p.acquisition_bounds is None:
            raise ValueError("GreennessLoader: resolve_runtime_params must run first")
        return _scene_source(p, p.acquisition_bounds)

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        from rasterio.warp import transform_bounds

        from ghsci.imagery import legacy_ee
        from ghsci.imagery.read import Grid
        from ghsci.imagery.stac import item_crs
        from ghsci.loaders import _artifact_cache as ac
        from ghsci.roi._geometry import resolve_metric_crs
        from ghsci.spatial.geo import reproject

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
        # The runner always supplies it; a direct caller resolves it here.
        source = ctx.resolved_source or _scene_source(p, acquisition.bounds)
        items: list[dict[str, Any]] = source.metadata["items"]
        details: dict[str, Any] = {
            "method": p.method,
            "stac_url": p.stac_url,
            "collection": p.collection,
            "year": p.year,
            "recipe_version": RECIPE_VERSION,
            "scenes_found": len(items),
        }
        if not items:
            _LOG.warning("greenness: no Sentinel-2 scene for %s", p.year)
            return _nothing_found(details, "no_scenes")

        legacy = p.method == "legacy_ee"
        extent = None
        without_mask: list[str] = []
        recipe: dict[str, Any] = {"recipe": RECIPE_VERSION}
        if legacy:
            crs = resolve_metric_crs(acquisition, p.metric_crs)
            projected = reproject(acquisition, src_crs="EPSG:4326", dst_crs=crs)
            grid = legacy_ee.grid(projected, crs)
            extent = legacy_ee.inside(projected, grid)
            scene = legacy_ee.scene_reader(grid, without_mask)
            recipe |= {"method": p.method, "region": acquisition.wkb_hex}
        else:
            crs = collections.Counter(item_crs(i) for i in items).most_common(1)[0][0]
            bounds = transform_bounds("EPSG:4326", crs, *acquisition.bounds)
            grid = Grid.covering(crs, bounds, p.resolution_m)
            scene = _reviewed_scene(grid)
        scene_ids = [str(i["id"]) for i in items]
        key = canonical_digest(recipe | {"grid": grid.__dict__, "scenes": scene_ids})
        used: list[int] = []

        def build(staging: Path) -> None:
            used.append(
                _build_composite(items, grid, scene, staging / "ndvi.tif", extent)
            )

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
            "resolution_m": grid.res,
            "scene_ids": scene_ids,
            "composite_cache": cached.outcome,
            **({"scenes_with_clear_pixels": used[0]} if used else {}),
            **(
                {"scenes_without_cloud_mask": sorted(without_mask)}
                if used and legacy
                else {}
            ),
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
        zonal = legacy_ee.centre_means if legacy else _zonal_means
        stats = zonal(
            composite,
            [_upstreams.decode_wkb_hex(f.geometry_wkb_hex) for f in targets],
            p.ndvi_threshold,
        )
        details["clear_observations_median"] = _clear_median(composite)
        if not np.isfinite(stats["ndvi"]).any():
            _LOG.warning("greenness: no clear pixel over the region in %s", p.year)
            return _nothing_found(details, "no_clear_pixel")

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


def _nothing_found(details: dict[str, Any], outcome: str) -> CuratedWriteBatch:
    """No observation, and none left of an earlier run: they sit on features other
    loaders keep, so an empty batch would leave them current."""
    return CuratedWriteBatch(
        retired_observation_scopes=list(OBSERVATION_SCOPES),
        details_json=details | {"outcome": outcome},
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
    "OBSERVATION_SCOPES",
    "GreennessExpectations",
    "GreennessLoader",
    "GreennessLoaderParams",
]
