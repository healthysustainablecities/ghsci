"""GreennessLoader: the annual Sentinel-2 NDVI behind the green-space family.

ADR 0019. Two routes build the composite, chosen by ``method`` in ``derive`` alone, and
the rest (observations, outcomes) is shared.

**Earth Engine** (``legacy_ee``, ``legacy_ee_scl``): Earth Engine evaluates legacy's own
expression, with the ``QA60`` or the ``SCL`` cloud mask, on legacy's 50 m grid: see
``ghsci.imagery.green_ee``, which also gives the grid, extent and zonal means. The
source is the list of scene ids Earth Engine averages, asked on every apply; the
composite is cached by method, region, grid and that list. It needs the server's Earth
Engine credential (``ghsci.imagery.earth_engine_client``): without it, or with Earth
Engine unreachable or refusing, the step fails naming the cause.

**Open data** (``reviewed``, the default): the rest of this docstring.

For the project's year the loader takes every Sentinel-2 L2A scene (Earth Search
``sentinel-2-c1-l2a``) over the acquisition region with less than
``max_scene_cloud_pct`` scene cloud, masks each scene's non-clear pixels by its scene
classification (``ghsci.imagery.composite.SCL_EXCLUDED``), and averages every clear
NDVI observation per 40 m pixel: the published LPUGS composite, on the buffered extent
so open spaces at the region's edge are seen. Scenes of one satellite pass are the same
observation where their tiles overlap, so a pixel counts once per pass
(``ghsci.imagery.sentinel2.index_pass_on_tiles``).

A 40 m pixel is the average of the 16 pixels of 10 m under it, which Earth Search
keeps in each band's file: the level legacy read, a sixteenth of the pixels. Each
tile is read on its own pixels at that level and nothing is warped remotely. A pixel
is clear only when every scene-classification pixel under it is.

The composite is built in the scenes' own UTM grid (the CRS most of them carry, on
the 40 m corner most of those share), and it is cached by its inputs: the grid, the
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
- the unbuffered region and each ``custom_area``: ``green_share``, measured the same
  way on the same pixels (ADR 0021). The areas come from ``custom_areas``, an optional
  upstream: a run without it (no area file, or that loader failed) writes nothing
  on them, so areas still current keep their last value.

No scene, or no clear pixel on any open space, cell or the region (the custom areas
never decide it), is not an error: the loader writes no NDVI observations, retires
what an earlier run wrote (every ``green_share``, the areas' included, with or
without ``custom_areas``), and records why in the run's details, and the indicators
that need them are not scheduled.

The loader is optional, because a run of every project reads a public service. If
the catalogue or the images cannot be reached, the step fails, the phase succeeds
with a warning, what an earlier run wrote stays current, and the next run tries again.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator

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

if TYPE_CHECKING:
    from ghsci.loaders._artifact_cache import CacheBuildResult

_LOG = logging.getLogger(__name__)

#: Moves every cached ``reviewed`` composite when the way one is built changes (the
#: Earth Engine route has its own, ``green_ee.RECIPE_VERSION``).
REVIEWED_RECIPE_VERSION = "3"
#: Every ``(feature type, attribute key)`` the loader writes.
OBSERVATION_SCOPES = (
    ("open_space", "ndvi_mean"),
    ("open_space", "ndvi_valid_share"),
    ("open_space", "ndvi_green"),
    ("grid_cell", "ndvi_mean"),
    ("grid_cell", "green_share"),
    ("region", "green_share"),
    ("custom_area", "green_share"),
)
OBSERVATION_KEYS = tuple(dict.fromkeys(key for _, key in OBSERVATION_SCOPES))


class GreennessLoaderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    method: Literal["reviewed", "legacy_ee", "legacy_ee_scl"] = "reviewed"
    """The route that builds the composite (ADR 0019)."""

    metric_crs: str | None = None
    """Earth Engine: the CRS of the 50 m grid (empty: the local UTM zone)."""

    year: int = Field(ge=2017, le=2100)
    """Calendar year of the scenes averaged (Sentinel-2 L2A is global from 2017)."""

    region_record_ref: str = "project_region"
    """The unbuffered region: its ``green_share``."""

    acquisition_region_record_ref: str = "project_region"
    """The region the composite covers (the buffered one when a buffer is set)."""

    acquisition_bounds: tuple[float, float, float, float] | None = None
    """Injected by ``resolve_runtime_params``: that region's bounds (EPSG:4326; Earth
    Engine: of its ``green_ee.SEARCH_BUFFER_M`` buffer), which the scene search needs
    before the reuse key, and which no setting knows."""

    stac_url: str = "https://earth-search.aws.element84.com/v1"
    """STAC API serving the scenes."""

    collection: str = "sentinel-2-c1-l2a"
    """Sentinel-2 L2A collection, Collection 1 (reflectance offset applied)."""

    max_scene_cloud_pct: float = Field(default=90.0, ge=0, le=100)
    """Scenes with at least this much cloud over their whole tile are skipped
    (``eo:cloud_cover``; legacy's 90)."""

    ndvi_threshold: float = Field(default=0.2, ge=-1, le=1)
    """NDVI at or above which a pixel counts as green (published 0.2)."""

    resolution_m: float = 40.0
    """``reviewed``: composite pixel size in metres, 10, 20 or 40. The scenes hold exact
    averages at 20 and 40 m only (40 is legacy's level)."""

    @field_validator("resolution_m")
    @classmethod
    def _a_size_the_scenes_hold(cls, value: float) -> float:
        if value not in (10.0, 20.0, 40.0):
            raise ValueError("must be 10, 20 or 40: the pixel sizes the scenes hold")
        return value


class GreennessExpectations(ExpectationSet):
    expected_min_observations: int = 0
    """``0``: a year with no clear scene writes none (see the module docstring)."""


def _scene_source(p: GreennessLoaderParams, bbox: tuple[float, ...]) -> ResolvedSource:
    """The year's scenes over ``bbox``: one search, read by the reuse key (their ids)
    and by ``derive`` (the items)."""
    from ghsci.imagery import sentinel2

    items = sentinel2.search(
        p.stac_url,
        p.collection,
        bbox,
        f"{p.year}-01-01",
        f"{p.year + 1}-01-01",
        p.max_scene_cloud_pct,
    )
    return ResolvedSource(
        source_key=f"{p.collection}/{p.year}",
        provider="stac",
        source_uri=p.stac_url,
        identity_sha256=tagged_digest("stac_scenes", [str(i["id"]) for i in items]),
        resolved_at=datetime.now(UTC),
        metadata={"items": items},
    )


def _ee_source(p: GreennessLoaderParams, bounds: tuple[float, ...]) -> ResolvedSource:
    """The ids of the scenes Earth Engine averages over ``bounds``: the reuse key."""
    from ghsci.imagery import green_ee

    ids = green_ee.scene_ids(p.year, bounds, p.max_scene_cloud_pct)
    return ResolvedSource(
        source_key=f"{green_ee.COLLECTION}/{p.year}",
        provider="earth_engine",
        source_uri="earthengine.googleapis.com",
        identity_sha256=tagged_digest("ee_scenes", ids),
        resolved_at=datetime.now(UTC),
        metadata={"scene_ids": ids},
    )


class _Composite(NamedTuple):
    """What a route hands the shared tail of ``derive``."""

    path: Path
    cached: CacheBuildResult
    key: str
    details: dict[str, Any]
    zonal: Callable[[Path, list[Any], float], dict[str, Any]]


def _zonal_means(
    composite: Path, geometries: list[Any], threshold: float
) -> dict[str, np.ndarray]:
    """Per geometry (EPSG:4326): coverage-weighted mean NDVI over valid pixels,
    the valid share of its area, and the green share of its valid pixels."""
    import rasterio

    from ghsci.imagery.zonal import band_means

    with rasterio.open(composite) as src:
        ndvi = src.read(1)
        profile = src.profile
    valid = np.isfinite(ndvi)
    green = np.where(valid, (ndvi >= threshold).astype(np.float32), np.nan)
    # band 2 has no nodata cell: its mean is the valid share of the area
    means = band_means(
        np.stack([ndvi, valid.astype(np.float32), green]), profile, geometries
    )
    return {"ndvi": means[:, 0], "valid": means[:, 1], "green": means[:, 2]}


@source_loader(
    provider="derived",
    integration_role="greenness",
    upstream_loaders=["region", "raster_grid", "open_space"],
    optional_upstream_loaders=["custom_areas"],
    transformation_steps=["derive"],
    standardized_contract="raster_v1",
    produces_observation_keys=list(OBSERVATION_KEYS),
    parameters=GreennessLoaderParams,
    expectation_set=GreennessExpectations,
    required=False,
)
class GreennessLoader:
    """Annual Sentinel-2 NDVI as observations on open spaces, grid cells, the
    region and custom areas (see the module docstring)."""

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
        if p.method == "reviewed":
            return params | {"acquisition_bounds": acquisition.bounds}
        from ghsci.imagery import green_ee
        from ghsci.roi._geometry import resolve_metric_crs

        crs = resolve_metric_crs(acquisition, p.metric_crs)
        return params | {"acquisition_bounds": green_ee.search_bounds(acquisition, crs)}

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
        if p.method == "reviewed":
            return _scene_source(p, p.acquisition_bounds)
        return _ee_source(p, p.acquisition_bounds)

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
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
        route = _open_data if p.method == "reviewed" else _earth_engine
        built = route(ctx, p, acquisition)
        if isinstance(built, CuratedWriteBatch):
            return built
        composite, cached, key, details, zonal = built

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
        areas = (
            [
                f
                for f in upstreams["custom_areas"].applied.get("features", [])
                if f.type_slug == "custom_area"
            ]
            if "custom_areas" in upstreams
            else []
        )
        targets = [*spaces, *cells, region, *areas]
        stats = zonal(
            composite,
            [_upstreams.decode_wkb_hex(f.geometry_wkb_hex) for f in targets],
            p.ndvi_threshold,
        )
        details["clear_observations_median"] = _clear_median(composite)
        # the areas never decide it: with or without them, the same outcome
        if not np.isfinite(stats["ndvi"][: len(targets) - len(areas)]).any():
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
            else:  # the region and the custom areas
                out.append(obs(f, "green_share", green, "fraction"))
        return CuratedWriteBatch(
            observations=out,
            details_json=details | {"outcome": "ok"},
            # a reused run never opens it: declared, it survives the run's pruning
            required_artifacts=[ac.required_artifact(cached, ["ndvi.tif"])],
        )


def _cache_composite(
    ctx: LoaderContext,
    key: str,
    version: str,
    build: Callable[[Path], None],
    input_manifest: dict[str, Any],
) -> CacheBuildResult:
    """The composite ``ndvi.tif``, built once per ``key`` in the tier-2 cache."""
    from ghsci.loaders import _artifact_cache as ac

    return ac.get_or_build_cached(
        ctx,
        ac.durable_base(ctx, "greenness", tier=2) / key[:16],
        ["ndvi.tif"],
        build,
        artifact_key=key,
        artifact_kind="sentinel2_annual_ndvi",
        producer="ghsci.loaders.greenness",
        producer_version=version,
        input_manifest=input_manifest,
        force=ctx.force_refresh,
    )


def _open_data(
    ctx: LoaderContext, p: GreennessLoaderParams, acquisition: Any
) -> _Composite | CuratedWriteBatch:
    """The ``reviewed`` composite, from Earth Search's scenes (module docstring)."""
    from ghsci.imagery import sentinel2
    from ghsci.imagery.composite import build_composite
    from ghsci.imagery.read import block_store

    # The runner always supplies it; a direct caller resolves it here.
    source = ctx.resolved_source or _scene_source(p, acquisition.bounds)
    items: list[dict[str, Any]] = source.metadata["items"]
    details: dict[str, Any] = {
        "method": p.method,
        "stac_url": p.stac_url,
        "collection": p.collection,
        "year": p.year,
        "recipe_version": REVIEWED_RECIPE_VERSION,
        "scenes_found": len(items),
    }
    if not items:
        _LOG.warning("greenness: no Sentinel-2 scene for %s", p.year)
        return _nothing_found(details, "no_scenes")

    grid = sentinel2.covering_grid(items, acquisition.bounds, p.resolution_m)
    scene_ids = [str(i["id"]) for i in items]
    key = canonical_digest(
        {"recipe": REVIEWED_RECIPE_VERSION, "grid": grid.__dict__, "scenes": scene_ids}
    )
    used: list[int] = []

    def build(staging: Path) -> None:
        with block_store(ctx) as blocks:
            scene = sentinel2.index_pass_on_tiles(grid, [("nir", "red")], blocks=blocks)
            used.append(
                build_composite(
                    sentinel2.passes(items),
                    grid,
                    scene,
                    staging / "ndvi.tif",
                    reads=sentinel2.MAX_READS,
                )
            )

    cached = _cache_composite(
        ctx,
        key,
        REVIEWED_RECIPE_VERSION,
        build,
        {"scene_ids": scene_ids, "grid": grid.__dict__},
    )
    details |= {
        "crs": grid.crs,
        "resolution_m": grid.res,
        "scene_ids": scene_ids,
        "composite_cache": cached.outcome,
        **({"scenes_with_clear_pixels": used[0]} if used else {}),
    }
    return _Composite(cached.root_path / "ndvi.tif", cached, key, details, _zonal_means)


def _earth_engine(
    ctx: LoaderContext, p: GreennessLoaderParams, acquisition: Any
) -> _Composite | CuratedWriteBatch:
    """The ``legacy_ee`` / ``legacy_ee_scl`` composite, evaluated by Earth Engine on
    legacy's grid over the region (``ghsci.imagery.green_ee``)."""
    from ghsci.imagery import green_ee
    from ghsci.roi._geometry import resolve_metric_crs
    from ghsci.spatial.geo import reproject

    crs = resolve_metric_crs(acquisition, p.metric_crs)
    # the scene list and the pixels are asked over the same extent
    bounds = green_ee.search_bounds(acquisition, crs)
    source = ctx.resolved_source or _ee_source(p, bounds)
    scene_ids: list[str] = source.metadata["scene_ids"]
    details: dict[str, Any] = {
        "method": p.method,
        "collection": green_ee.COLLECTION,
        "year": p.year,
        "recipe_version": green_ee.RECIPE_VERSION,
        "scenes_found": len(scene_ids),
    }
    if not scene_ids:
        _LOG.warning("greenness: no Sentinel-2 scene on Earth Engine for %s", p.year)
        return _nothing_found(details, "no_scenes")

    projected = reproject(acquisition, src_crs="EPSG:4326", dst_crs=crs)
    grid = green_ee.grid(projected, crs)
    key = canonical_digest(
        {
            "recipe": green_ee.RECIPE_VERSION,
            "method": p.method,
            "region": acquisition.wkb_hex,
            "grid": grid.__dict__,
            "scenes": scene_ids,
        }
    )
    took: list[float] = []

    def build(staging: Path) -> None:
        start = time.monotonic()
        green_ee.build(
            p.year,
            projected,
            grid,
            green_ee.MASK_OF_METHOD[p.method],
            bounds,
            p.max_scene_cloud_pct,
            staging / "ndvi.tif",
        )
        took.append(time.monotonic() - start)

    cached = _cache_composite(
        ctx,
        key,
        green_ee.RECIPE_VERSION,
        build,
        {"scene_ids": scene_ids, "grid": grid.__dict__},
    )
    details |= {
        "crs": crs,
        "resolution_m": grid.res,
        "scene_ids": scene_ids,
        "composite_cache": cached.outcome,
        **({"request_s": round(took[0], 1)} if took else {}),
    }
    return _Composite(
        cached.root_path / "ndvi.tif", cached, key, details, green_ee.centre_means
    )


def _nothing_found(details: dict[str, Any], outcome: str) -> CuratedWriteBatch:
    """No observation, and none left of an earlier run: they sit on features other
    loaders keep, so an empty batch would leave them current. Retirement is by key,
    so every ``green_share`` goes, the areas' included."""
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
