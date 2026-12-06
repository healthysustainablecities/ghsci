"""NdviYearLoader: the year's Sentinel-2 NDVI, kept as a layer of its own.

A layer loader (``ghsci.imagery.layers``): it builds the annual composite the
green-space family reads, keeps it in the project's durable store, and emits one
``ndvi_year`` feature that points to the file. ``GreennessLoader`` names this loader
as an upstream and only measures the file. ADR 0019 gives the two profiles that build
the composite, chosen by ``method``. ``legacy_ee`` is legacy's own raster, defects
included: see ``ghsci.imagery.legacy_ee``, which also gives its grid and extent. The
rest of this docstring is ``reviewed``.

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
builds a new composite, and the sentinel records which scenes it used.

The scene list is also the loader's source (``resolve_source_with_context``), asked
of the STAC API on every apply and in the reuse key. So an identical re-apply writes
nothing and reads no pixel, and a new scene still re-derives.

The sentinel is written from the ``meta.json`` kept beside the file, so a run that
finds the composite writes the feature of the run that built it. With no scene there
is no file: the sentinel says so (``path`` null, ``reason``), and the loaders
downstream do what they do with no scene.

The loader is optional, because a run of every project reads a public service. If
the catalogue or the images cannot be reached, the step fails, the loaders that read
the layer are skipped, the phase succeeds with a warning, what an earlier run wrote
stays current, and the next run tries again.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ghsci._hashing import canonical_digest, tagged_digest
from ghsci.domain import SourceUpdateMode
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
    ResolvedSource,
)
from ghsci.storage.ids import FeatureTypeId

_LOG = logging.getLogger(__name__)

#: Moves every cached ``legacy_ee`` composite when the way one is built changes.
RECIPE_VERSION = "2"
#: The same for ``reviewed``: its own, so a change to one profile leaves the other's
#: composites where they are.
REVIEWED_RECIPE_VERSION = "3"
LAYER_TYPE = "ndvi_year"
TIF = "ndvi.tif"
#: In file order: the mean of clear observations, and how many there were.
BANDS = ["ndvi", "ndvi_count"]


class NdviYearLoaderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_type_id: FeatureTypeId
    """The ``ndvi_year`` feature type, which provisioning creates."""

    method: Literal["reviewed", "legacy_ee"] = "reviewed"
    """The profile that builds the composite (ADR 0019)."""

    metric_crs: str | None = None
    """``legacy_ee``: the CRS of the 50 m grid (empty: the local UTM zone)."""

    year: int = Field(ge=2017, le=2100)
    """Calendar year of the scenes averaged (Sentinel-2 L2A is global from 2017)."""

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

    resolution_m: float = 40.0
    """``reviewed``: composite pixel size in metres, 10, 20 or 40. The scenes hold exact
    averages at 20 and 40 m only (40 is legacy's level)."""

    @field_validator("resolution_m")
    @classmethod
    def _a_size_the_scenes_hold(cls, value: float) -> float:
        if value not in (10.0, 20.0, 40.0):
            raise ValueError("must be 10, 20 or 40: the pixel sizes the scenes hold")
        return value


class NdviYearExpectations(ExpectationSet):
    expected_min_features: int = 1
    """Always the one sentinel, with or without a file."""


def _scene_source(p: NdviYearLoaderParams, bbox: tuple[float, ...]) -> ResolvedSource:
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


@source_loader(
    provider="derived",
    integration_role="ndvi_year",
    upstream_loaders=["region"],
    transformation_steps=["derive"],
    standardized_contract="raster_v1",
    produces_feature_types=[LAYER_TYPE],
    parameters=NdviYearLoaderParams,
    expectation_set=NdviYearExpectations,
    required=False,
)
class NdviYearLoader:
    """The year's Sentinel-2 NDVI as a stored layer (see the module docstring)."""

    @classmethod
    def resolve_runtime_params(
        cls,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        p = NdviYearLoaderParams.model_validate(params)
        acquisition = _upstreams.region_polygon(
            upstreams["region"],
            p.acquisition_region_record_ref,
            loader_name="NdviYearLoader",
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
        p = NdviYearLoaderParams.model_validate(params)
        if p.acquisition_bounds is None:
            raise ValueError("NdviYearLoader: resolve_runtime_params must run first")
        return _scene_source(p, p.acquisition_bounds)

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        from ghsci.imagery import layers, legacy_ee, sentinel2
        from ghsci.imagery.composite import DEFAULT_READS, build_composite
        from ghsci.imagery.read import block_store
        from ghsci.roi._geometry import resolve_metric_crs
        from ghsci.spatial.geo import reproject

        p = NdviYearLoaderParams.model_validate(ctx.params)
        acquisition = _upstreams.region_polygon(
            upstreams["region"],
            p.acquisition_region_record_ref,
            loader_name="NdviYearLoader",
        )
        # The runner always supplies it; a direct caller resolves it here.
        source = ctx.resolved_source or _scene_source(p, acquisition.bounds)
        items: list[dict[str, Any]] = source.metadata["items"]
        legacy = p.method == "legacy_ee"
        version = RECIPE_VERSION if legacy else REVIEWED_RECIPE_VERSION
        scene_ids = [str(i["id"]) for i in items]
        details: dict[str, Any] = {
            "method": p.method,
            "stac_url": p.stac_url,
            "collection": p.collection,
            "year": p.year,
            "recipe_version": version,
            "scenes_found": len(items),
        }
        # facts of this run, not of the file: two years that find the same scenes
        # share one file, and each run's sentinel carries its own period
        run: dict[str, Any] = {
            "period": [f"{p.year}-01-01", f"{p.year + 1}-01-01"],
            "method": p.method,
            "scenes_found": len(items),
        }

        def batch(cached: Any, outcome: str, **more: Any) -> CuratedWriteBatch:
            return CuratedWriteBatch(
                features=[
                    layers.layer_sentinel(
                        ctx,
                        feature_type_id=p.feature_type_id,
                        type_slug=LAYER_TYPE,
                        geometry=acquisition,
                        cached=cached,
                        tif=TIF,
                        run=run | more,
                    )
                ],
                details_json=details | {"outcome": outcome},
                # a reused run never opens it: declared, it survives the run's pruning
                required_artifacts=(
                    [layers.layer_artifact(cached, TIF)] if cached is not None else []
                ),
            )

        if not items:
            _LOG.warning("ndvi_year: no Sentinel-2 scene for %s", p.year)
            return batch(
                None,
                "no_scenes",
                reason="no_scenes",
                bands=BANDS,
                scene_ids=[],
                scenes_with_clear_pixels=0,
                scenes_without_cloud_mask=[],
            )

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
            observed = sentinel2.passes(items)
        key = canonical_digest(recipe | {"grid": grid.__dict__, "scenes": scene_ids})

        def build(staging: Path) -> dict[str, Any]:
            with block_store(ctx) as blocks:
                scene: Any = (
                    legacy_ee.scene_reader(grid, without_mask)
                    if legacy
                    else sentinel2.index_pass_on_tiles(
                        grid, [("nir", "red")], blocks=blocks
                    )
                )
                used = build_composite(
                    observed,
                    grid,
                    scene,
                    staging / TIF,
                    extent=extent,
                    reads=DEFAULT_READS if legacy else sentinel2.MAX_READS,
                )
            return {
                "scenes_with_clear_pixels": used,
                "scenes_without_cloud_mask": sorted(without_mask),
            }

        cached = layers.build_layer(
            ctx,
            namespace="ndvi_year",
            key=key,
            tif=TIF,
            meta={
                "bands": BANDS,
                "grid": dict(grid.__dict__),
                "layer_key": key,
                "scene_ids": scene_ids,
            },
            build=build,
            artifact_kind="sentinel2_annual_ndvi",
            producer="ghsci.loaders.ndvi_year",
            producer_version=version,
            input_manifest={"scene_ids": scene_ids, "grid": grid.__dict__},
        )
        details["composite_cache"] = cached.outcome
        return batch(cached, "ok")


__all__ = [
    "BANDS",
    "LAYER_TYPE",
    "RECIPE_VERSION",
    "REVIEWED_RECIPE_VERSION",
    "TIF",
    "NdviYearExpectations",
    "NdviYearLoader",
    "NdviYearLoaderParams",
]
