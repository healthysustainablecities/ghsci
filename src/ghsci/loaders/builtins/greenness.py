"""GreennessLoader: the annual Sentinel-2 NDVI behind the green-space family.

ADR 0019. Two profiles build the composite, chosen by ``method``. ``legacy_ee`` is
legacy's own raster, defects included: see ``ghsci.imagery.legacy_ee``, which also
gives its grid, extent and zonal means. The rest of this docstring is ``reviewed``,
the default.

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
- the unbuffered region: ``ndvi_mean`` and ``green_share``; each ``custom_area``:
  ``green_share``; all measured the same way on the same pixels (ADR 0021). The areas come from ``custom_areas``, an optional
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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ghsci._hashing import canonical_digest, tagged_digest
from ghsci.domain import SourceUpdateMode
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins.open_space import PUBLIC_GEOMETRY_KEY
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

#: Moves every cached ``legacy_ee`` composite when the way one is built changes.
RECIPE_VERSION = "2"
#: The same for ``reviewed``: its own, so a change to one profile leaves the other's
#: composites where they are.
REVIEWED_RECIPE_VERSION = "3"
#: Every ``(feature type, attribute key)`` the loader writes.
OBSERVATION_SCOPES = (
    ("open_space", "ndvi_mean"),
    ("open_space", "ndvi_valid_share"),
    ("open_space", "ndvi_green"),
    ("grid_cell", "ndvi_mean"),
    ("grid_cell", "green_share"),
    ("region", "ndvi_mean"),
    ("region", "green_share"),
    ("custom_area", "green_share"),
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
        from ghsci.imagery import legacy_ee, sentinel2
        from ghsci.imagery.composite import DEFAULT_READS, build_composite
        from ghsci.imagery.read import block_store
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
        legacy = p.method == "legacy_ee"
        version = RECIPE_VERSION if legacy else REVIEWED_RECIPE_VERSION
        details: dict[str, Any] = {
            "method": p.method,
            "stac_url": p.stac_url,
            "collection": p.collection,
            "year": p.year,
            "recipe_version": version,
            "scenes_found": len(items),
        }
        if not items:
            _LOG.warning("greenness: no Sentinel-2 scene for %s", p.year)
            return _nothing_found(details, "no_scenes")

        extent = None
        without_mask: list[str] = []
        recipe: dict[str, Any] = {"recipe": version}
        observed: list[Any]
        if legacy:
            crs = resolve_metric_crs(acquisition, p.metric_crs)
            projected = reproject(acquisition, src_crs="EPSG:4326", dst_crs=crs)
            grid = legacy_ee.grid(projected, crs)
            extent = legacy_ee.inside(projected, grid)
            observed = items
            recipe |= {"method": p.method, "region": acquisition.wkb_hex}
        else:
            grid = sentinel2.covering_grid(items, acquisition.bounds, p.resolution_m)
            crs = grid.crs
            observed = sentinel2.passes(items)
        scene_ids = [str(i["id"]) for i in items]
        key = canonical_digest(recipe | {"grid": grid.__dict__, "scenes": scene_ids})
        used: list[int] = []

        def build(staging: Path) -> None:
            with block_store(ctx) as blocks:
                scene: Any = (
                    legacy_ee.scene_reader(grid, without_mask)
                    if legacy
                    else sentinel2.index_pass_on_tiles(
                        grid, [("nir", "red")], blocks=blocks
                    )
                )
                used.append(
                    build_composite(
                        observed,
                        grid,
                        scene,
                        staging / "ndvi.tif",
                        extent=extent,
                        reads=DEFAULT_READS if legacy else sentinel2.MAX_READS,
                    )
                )

        cached = ac.get_or_build_cached(
            ctx,
            ac.durable_base(ctx, "greenness", tier=2) / key[:16],
            ["ndvi.tif"],
            build,
            artifact_key=key,
            artifact_kind="sentinel2_annual_ndvi",
            producer="ghsci.loaders.greenness",
            producer_version=version,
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
        zonal = legacy_ee.centre_means if legacy else _zonal_means
        stats = zonal(
            composite,
            [
                _upstreams.decode_wkb_hex(
                    # legacy measures a park on its public part (``geom_public``)
                    (legacy and (f.attributes_json or {}).get(PUBLIC_GEOMETRY_KEY))
                    or f.geometry_wkb_hex
                )
                for f in targets
            ],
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
            elif f.type_slug == "custom_area":
                out.append(obs(f, "green_share", green, "fraction"))
            else:  # the region
                out += [
                    obs(f, "ndvi_mean", ndvi, "NDVI"),
                    obs(f, "green_share", green, "fraction"),
                ]
        return CuratedWriteBatch(
            observations=out,
            details_json=details | {"outcome": "ok"},
            # a reused run never opens it: declared, it survives the run's pruning
            required_artifacts=[ac.required_artifact(cached, ["ndvi.tif"])],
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
