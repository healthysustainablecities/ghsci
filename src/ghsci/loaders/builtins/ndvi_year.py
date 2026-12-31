"""NdviYearLoader: the year's Sentinel-2 NDVI, kept as a layer of its own.

A layer loader (``ghsci.loaders.builtins._imagery_layers``): it builds the annual composite the
green-space family reads, keeps it in the project's durable store, and emits one
``ndvi_year`` feature that points to the file. ``GreennessLoader`` names this loader
as an upstream and only measures the file. ``method`` chooses who builds it (ADR 0023).
``legacy_ee`` and ``legacy_ee_scl`` ask Earth Engine for legacy's own expression on
legacy's grid, with the QA60 or the SCL cloud mask: see ``ghsci.imagery.green_ee``,
whose scene ids are then the source. The rest of this docstring is ``reviewed``, the
open-data pipeline (ADR 0019).

For the project's year the loader takes every Sentinel-2 L2A scene (Earth Search
``sentinel-2-c1-l2a``) over the acquisition region with less than
``max_scene_cloud_pct`` scene cloud, masks each scene's non-clear pixels by its scene
classification (``ghsci.imagery.scl.SCL_EXCLUDED``), and averages every clear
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

The scene list is also the loader's source (``resolve_source_with_context``) and the
project's pin: only its ids are kept, and ``derive`` reads the items by id. An
ordinary run reuses the pinned list (and fails with ``SourcePinUnavailable`` if a
pinned scene was withdrawn); a new scene reaches the project only through "Check for
source updates", or a change of what chooses the scenes (``source_selector``: method,
catalogue, year, extent, cloud limit). So an identical re-apply writes nothing and
reads no pixel. Earth Engine's route pins its ``PRODUCT_ID`` list the same way and
builds from exactly those scenes.

The sentinel is written from the ``meta.json`` kept beside the file, so a run that
finds the composite writes the feature of the run that built it. With no scene there
is no file: the sentinel says so (``path`` null, ``reason``), and the loaders
downstream do what they do with no scene.

The loader is optional, because a run of every project reads a remote service: Earth
Search, or Earth Engine under its methods. If the scenes cannot be listed or read, or
Earth Engine is not configured on the server, the step fails, the loaders that read
the layer are skipped, the phase succeeds with a warning, what an earlier run wrote
stays current, and the next run tries again.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, NamedTuple

from pydantic import Field, field_validator

from ghsci._hashing import canonical_digest, tagged_digest
from ghsci.domain import SourceUpdateMode
from ghsci.imagery.grid import Grid
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._layer_roles import (
    NDVI_YEAR,
    LayerParams,
    Sentinel2Search,
)
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.pins import require_held
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
    ResolvedSource,
)
from ghsci.settings.green_space import EARTH_ENGINE_METHODS

_LOG = logging.getLogger(__name__)

#: Moves every cached ``reviewed`` composite when the way one is built changes (the
#: Earth Engine route has its own, ``green_ee.RECIPE_VERSION``).
REVIEWED_RECIPE_VERSION = "3"
TIF = "ndvi.tif"
#: In file order: the mean of clear observations, and how many there were.
BANDS = ["ndvi", "ndvi_count"]
#: The panel's name for this source in ``SourcePinUnavailable``.
_DATASET = "Sentinel-2 images, year"


class NdviYearLoaderParams(LayerParams, Sentinel2Search):
    method: Literal["reviewed", "legacy_ee", "legacy_ee_scl"]
    """Who builds the composite: the open-data pipeline, or Earth Engine (ADR 0023).
    No default: ``GreenSpaceConfig.method`` holds it."""

    metric_crs: str | None = None
    """Earth Engine: the CRS of the 50 m grid (empty: the run's, read from the region)."""

    year: int = Field(ge=2017, le=2100)
    """Calendar year of the scenes averaged (Sentinel-2 L2A is global from 2017)."""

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


def _metric_crs(p: NdviYearLoaderParams, upstreams: dict[str, Any]) -> str:
    """Earth Engine's grid CRS: the project's, else the run's."""
    return p.metric_crs or _upstreams.run_metric_crs(
        upstreams["region"], loader_name="NdviYearLoader"
    )


def _bounds(p: NdviYearLoaderParams) -> tuple[float, float, float, float]:
    if p.acquisition_bounds is None:
        raise ValueError("NdviYearLoader: resolve_runtime_params must run first")
    return p.acquisition_bounds


def _selector(p: NdviYearLoaderParams) -> str:
    """What chooses the scenes: a pin stands only while it is unchanged."""
    return tagged_digest(
        "ndvi_year_source_v1",
        p.method,
        p.stac_url,
        p.collection,
        p.year,
        [float(b) for b in _bounds(p)],
        p.max_scene_cloud_pct,
    )


def _scene_source(p: NdviYearLoaderParams) -> ResolvedSource:
    """The year's scenes over the acquisition bounds, by id: the reuse key, and what
    ``derive`` reads (``_items``)."""
    from ghsci.imagery import sentinel2

    items = sentinel2.search(
        p.stac_url,
        p.collection,
        _bounds(p),
        f"{p.year}-01-01",
        f"{p.year + 1}-01-01",
        p.max_scene_cloud_pct,
    )
    ids = [str(i["id"]) for i in items]
    return ResolvedSource(
        source_key=_selector(p),
        provider="stac",
        source_uri=p.stac_url,
        identity_sha256=tagged_digest("stac_scenes", ids),
        resolved_at=datetime.now(UTC),
        metadata={"scene_ids": ids},
    )


def _ee_source(p: NdviYearLoaderParams) -> ResolvedSource:
    """The ids of the scenes Earth Engine averages over the bounds: the reuse key."""
    from ghsci.imagery import green_ee

    ids = green_ee.scene_ids(p.year, _bounds(p), p.max_scene_cloud_pct)
    return ResolvedSource(
        source_key=_selector(p),
        provider="earth_engine",
        source_uri="earthengine.googleapis.com",
        identity_sha256=tagged_digest("ee_scenes", ids),
        resolved_at=datetime.now(UTC),
        metadata={"scene_ids": ids},
    )


def _items(p: NdviYearLoaderParams, ids: list[str]) -> list[dict[str, Any]]:
    """The STAC items of ``ids``; ``SourcePinUnavailable`` if one is gone."""
    from ghsci.imagery import sentinel2

    items = sentinel2.items_by_id(p.stac_url, p.collection, ids)
    require_held(_DATASET, ids, (str(i["id"]) for i in items))
    return items


@source_loader(
    provider="derived",
    integration_role=NDVI_YEAR,
    upstream_loaders=["region"],
    transformation_steps=["derive"],
    standardized_contract="raster_v1",
    produces_feature_types=[NDVI_YEAR],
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
        if p.method not in EARTH_ENGINE_METHODS:
            return params | {"acquisition_bounds": acquisition.bounds}
        from ghsci.imagery import green_ee

        crs = _metric_crs(p, upstreams)
        return params | {"acquisition_bounds": green_ee.search_bounds(acquisition, crs)}

    @classmethod
    def source_selector(cls, params: dict[str, Any]) -> dict[str, str]:
        return {"": _selector(NdviYearLoaderParams.model_validate(params))}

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
        """The project's pinned scene list (``pinned[""]``), checked to be still
        served, or a fresh search when there is no pin (a first run, a changed
        selector, or an update check). A new scene reaches a pinned project only
        through the update check."""
        p = NdviYearLoaderParams.model_validate(params)
        pin = pinned.get("")
        earth_engine = p.method in EARTH_ENGINE_METHODS
        if pin is None:
            return {"": _ee_source(p) if earth_engine else _scene_source(p)}
        ids: list[str] = list(pin.metadata["scene_ids"])
        if earth_engine:
            from ghsci.imagery import green_ee

            held = green_ee.images_by_product_id(p.year, _bounds(p), ids)
            require_held(_DATASET, ids, held)
        else:
            _items(p, ids)
        return {"": pin}

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        from ghsci.loaders.builtins import _imagery_layers as layers

        p = NdviYearLoaderParams.model_validate(ctx.params)
        acquisition = _upstreams.region_polygon(
            upstreams["region"],
            p.acquisition_region_record_ref,
            loader_name="NdviYearLoader",
        )
        route = (
            _earth_engine(ctx, p, acquisition, _metric_crs(p, upstreams))
            if p.method in EARTH_ENGINE_METHODS
            else _open_data(ctx, p, acquisition)
        )
        details: dict[str, Any] = {
            "method": p.method,
            "year": p.year,
            **route.details,
            "scenes_found": len(route.scene_ids),
        }
        # facts of this run, not of the file: two years that find the same scenes
        # share one file, and each run's sentinel carries its own period
        run: dict[str, Any] = {
            "period": [f"{p.year}-01-01", f"{p.year + 1}-01-01"],
            "method": p.method,
            "scenes_found": len(route.scene_ids),
        }

        def batch(cached: Any, outcome: str, **more: Any) -> CuratedWriteBatch:
            return layers.layer_batch(
                ctx,
                feature_type_id=p.feature_type_id,
                type_slug=NDVI_YEAR,
                geometry=acquisition,
                cached=cached,
                tifs=(TIF,),
                run=run | more,
                details=details | {"outcome": outcome},
            )

        if not route.scene_ids:
            _LOG.warning("ndvi_year: no Sentinel-2 scene for %s", p.year)
            return batch(None, "no_scenes", **layers.no_scenes(BANDS))

        grid = route.grid()
        key = canonical_digest(
            route.recipe | {"grid": grid.__dict__, "scenes": route.scene_ids}
        )
        cached = layers.build_layer(
            ctx,
            namespace=NDVI_YEAR,
            key=key,
            tifs=(TIF,),
            bands=BANDS,
            grid=dict(grid.__dict__),
            scene_ids=route.scene_ids,
            build=lambda staging: route.build(grid, staging / TIF),
            artifact_kind="sentinel2_annual_ndvi",
            producer="ghsci.loaders.ndvi_year",
            producer_version=str(route.recipe["recipe"]),
            input_manifest={
                "method": p.method,
                "scene_ids": route.scene_ids,
                "grid": grid.__dict__,
            },
        )
        details["composite_cache"] = cached.outcome
        return batch(cached, "ok")


class _Route(NamedTuple):
    """What one way of building the composite hands ``derive``."""

    scene_ids: list[str]
    details: dict[str, Any]
    #: The cache key's recipe part; ``recipe["recipe"]`` is its version.
    recipe: dict[str, Any]
    grid: Callable[[], Grid]
    #: Writes the file at the path given; returns what only a build knows.
    build: Callable[[Grid, Path], dict[str, Any]]


def _open_data(ctx: LoaderContext, p: NdviYearLoaderParams, acquisition: Any) -> _Route:
    """``reviewed``: every clear Sentinel-2 observation of the year from Earth
    Search, averaged here (see the module docstring)."""
    from ghsci.imagery import sentinel2
    from ghsci.imagery.composite import build_composite
    from ghsci.imagery.read import block_store

    # The runner always supplies it; a direct caller resolves it here.
    source = ctx.resolved_sources.get("") or _scene_source(
        p.model_copy(update={"acquisition_bounds": acquisition.bounds})
    )
    items = _items(p, list(source.metadata["scene_ids"]))

    def build(grid: Grid, out: Path) -> dict[str, Any]:
        with block_store(ctx) as blocks:
            used = build_composite(
                sentinel2.passes(items),
                grid,
                sentinel2.index_pass_on_tiles(grid, [("nir", "red")], blocks=blocks),
                out,
                reads=sentinel2.MAX_READS,
            )
        return {"scenes_with_clear_pixels": used}

    return _Route(
        scene_ids=[str(i["id"]) for i in items],
        details={
            "stac_url": p.stac_url,
            "collection": p.collection,
            "recipe_version": REVIEWED_RECIPE_VERSION,
        },
        recipe={"recipe": REVIEWED_RECIPE_VERSION},
        grid=lambda: sentinel2.covering_grid(items, acquisition.bounds, p.resolution_m),
        build=build,
    )


def _earth_engine(
    ctx: LoaderContext, p: NdviYearLoaderParams, acquisition: Any, crs: str
) -> _Route:
    """``legacy_ee`` / ``legacy_ee_scl``: legacy's expression, evaluated by Earth
    Engine on legacy's grid over the region (``ghsci.imagery.green_ee``)."""
    from ghsci.imagery import green_ee
    from ghsci.spatial.geo import reproject

    # the scene list is asked over the extent ``resolve_runtime_params`` set
    bounds = _bounds(p)
    source = ctx.resolved_sources.get("") or _ee_source(p)
    scene_ids = list(source.metadata["scene_ids"])
    projected = reproject(acquisition, src_crs="EPSG:4326", dst_crs=crs)

    def build(grid: Grid, out: Path) -> dict[str, Any]:
        start = time.monotonic()
        # exactly the listed scenes, so a pinned list builds what it names
        green_ee.build(
            p.year,
            bounds,
            scene_ids,
            projected,
            grid,
            green_ee.MASK_OF_METHOD[p.method],
            out,
        )
        # Earth Engine averages the scenes itself and does not say which had a
        # clear pixel
        return {
            "scenes_with_clear_pixels": None,
            "request_s": round(time.monotonic() - start, 1),
        }

    return _Route(
        scene_ids=scene_ids,
        details={
            "collection": green_ee.COLLECTION,
            "recipe_version": green_ee.RECIPE_VERSION,
        },
        recipe={
            "recipe": green_ee.RECIPE_VERSION,
            "method": p.method,
            "region": acquisition.wkb_hex,
        },
        grid=lambda: green_ee.grid(projected, crs),
        build=build,
    )


__all__ = [
    "NdviYearExpectations",
    "NdviYearLoader",
    "NdviYearLoaderParams",
]
