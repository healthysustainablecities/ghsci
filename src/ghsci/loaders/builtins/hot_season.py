"""The two hot-season layers the heat vulnerability index reads (ADR 0019).

Layer loaders (``ghsci.imagery.layers``): each finds the region's hot season, composites
its sensor's scenes of that season over the acquisition region, keeps the composite in
the project's durable store, and emits one feature that points to the file.
``UrbanHeatLoader`` names both as upstreams and only measures the files.

- ``landsat_hot_season``: every Tier 1 Landsat 8 and 9 surface-temperature scene, as land
  surface temperature and surface-reflectance albedo, on the scenes' own 30 m pixels
  (``ghsci.imagery.landsat``);
- ``s2_hot_season``: every Sentinel-2 L2A scene under ``max_scene_cloud_pct``, as NDVI
  and NDBI from the 40 m averages each file keeps, on the tiles' own pixels, with water
  masked as well as cloud, so that water does not score as sensitive. A pixel counts
  once per satellite pass, and only when every classification pixel under it is clear
  (``ghsci.imagery.sentinel2.index_pass_on_tiles``, the green index's read).

The season is the four hottest months of CHELSA's climate over the unbuffered region
(``ghsci.imagery.chelsa``), or four months the project fixes, and the last one that has
ended in the project's year. Both loaders find it through the same function, each for
itself: the twelve monthly means are read once per region and kept in the shared
download store.

Nothing is warped remotely, and every block read goes through the shared image block
store (``ghsci.imagery.read.block_store``): the red, near-infrared and classification
blocks are the green index's, and a second project, a repair or a rebuilt composite
downloads none.

A composite is cached by its grid and exact list of scene ids, so a new or reprocessed
scene builds a new one. The season and the scene list are also each loader's source
(``resolve_source_with_context``), asked for on every apply and in the reuse key. So an
identical re-apply writes nothing and reads no pixel, and a new scene, or a season that
has since ended, still re-derives. The window is not in the file's key: two windows
that find the same scenes share one file, and each run's feature carries its own period.

The feature is written from the ``meta.json`` kept beside the file, so a run that finds
the composite writes the feature of the run that built it. With no scene there is no
file: the feature says so (``path`` null, ``reason``).

The loaders are optional, because a run of every project reads public services. If a
catalogue, the climate or the images cannot be reached, the step fails, the loader that
reads the layers is skipped, the phase succeeds with a warning, what an earlier run
wrote stays current, and the next run tries again.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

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

#: Moves every cached hot-season composite when the way one is built changes, and the
#: climate-zone clip ``UrbanHeatLoader`` keeps beside them.
RECIPE_VERSION = "3"
LANDSAT_TYPE = "landsat_hot_season"
S2_TYPE = "s2_hot_season"
#: The pixels Sentinel-2 is read at: the average each file keeps, the green index's
#: (ADR 0019). Not a setting.
SENTINEL2_RES_M = 40.0
#: Scene classification 6: water is masked here, not only cloud.
_SCL_WATER = 6


class HotSeasonParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_type_id: FeatureTypeId
    """The layer's feature type, which provisioning creates."""

    year: int = Field(ge=2017, le=2100)
    """The hot season's year; the last season that has ended is used."""

    season: Literal["chelsa_tasmax", "fixed"] = "chelsa_tasmax"
    """How the hot season is found."""

    season_start_month: int = Field(default=6, ge=1, le=12)
    """``fixed``: the first of the season's four months."""

    region_record_ref: str = "project_region"
    """The unbuffered region: the climate is read over it."""

    acquisition_region_record_ref: str = "project_region"
    """The region the composite covers (the buffered one when a buffer is set)."""

    acquisition_bounds: tuple[float, float, float, float] | None = None
    """Injected by ``resolve_runtime_params``: that region's bounds (EPSG:4326), which
    the scene search needs before the reuse key, and which no setting knows."""

    monthly_tasmax: list[float] | None = None
    """Injected by ``resolve_runtime_params`` under ``chelsa_tasmax``: the region's
    twelve monthly means, which the season needs before the reuse key."""

    fetch_cache_dir: str | None = None
    """Injected by the resolver: the shared download store the monthly means are kept
    in (``DeploymentConfig.cache.dir_for("climate")``). Without it they are read on
    every run."""

    fetch_cache_catalog_path: str | None = None
    """Injected by the resolver: the shared artifact catalog, for the same store."""

    fetch_cache_enabled: bool = True
    """Injected by the resolver: ``DeploymentConfig.cache.enabled``, which the hook
    cannot read (it runs before a ``LoaderContext`` exists)."""


class S2HotSeasonParams(HotSeasonParams):
    stac_url: str = "https://earth-search.aws.element84.com/v1"
    """STAC API serving the Sentinel-2 scenes."""

    collection: str = "sentinel-2-c1-l2a"
    """Sentinel-2 L2A collection, Collection 1 (reflectance offset applied)."""

    max_scene_cloud_pct: float = Field(default=90.0, ge=0, le=100)
    """Scenes with at least this much cloud over their whole tile are skipped
    (``eo:cloud_cover``)."""


class HotSeasonExpectations(ExpectationSet):
    expected_min_features: int = 1
    """Always the one feature, with or without a file."""


class _HotSeasonLayer:
    """What the two loaders share: the season, the source, the build and the feature.
    A loader states its sensor's file, bands, search, grid and reader."""

    PARAMS: ClassVar[type[HotSeasonParams]] = HotSeasonParams
    TYPE: ClassVar[str]
    #: Names the sensor in the composite's key and file, as before the layers.
    SENSOR: ClassVar[str]
    #: In file order: the two means, then how many clear readings each had.
    BANDS: ClassVar[list[str]]

    @classmethod
    def tif(cls) -> str:
        return f"{cls.SENSOR}.tif"

    @classmethod
    def _catalogue(cls, p: Any) -> str:
        """The STAC API the scenes are searched in."""
        raise NotImplementedError

    @classmethod
    def _search(cls, p: Any, start: str, end: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    @classmethod
    def _grid(
        cls, items: list[dict[str, Any]], bounds: tuple[float, float, float, float]
    ) -> Any:
        raise NotImplementedError

    @classmethod
    def _composite(
        cls, items: list[dict[str, Any]], grid: Any, out: Path, blocks: Any
    ) -> int:
        """The composite of ``items`` on ``grid`` at ``out``; how many scenes added a
        clear pixel."""
        raise NotImplementedError

    @classmethod
    def _source(cls, p: Any, today: date) -> ResolvedSource:
        """The season that has ended by ``today`` and this sensor's scenes of it."""
        from ghsci.imagery import chelsa

        if p.acquisition_bounds is None:
            raise ValueError(f"{cls.__name__}: resolve_runtime_params must run first")
        start, end, start_month = chelsa.hot_season(
            p.season_start_month, p.monthly_tasmax, p.year, today
        )
        items = cls._search(p, start, end)
        return ResolvedSource(
            source_key=f"{cls.TYPE}/{p.year}",
            provider="stac",
            source_uri=cls._catalogue(p),
            identity_sha256=tagged_digest(
                "hot_season_scenes", [start, end], [str(i["id"]) for i in items]
            ),
            resolved_at=datetime.now(UTC),
            metadata={
                "hot_season": [start, end],
                "start_month": start_month,
                "monthly_tasmax": p.monthly_tasmax,
                "items": items,
            },
        )

    @classmethod
    def resolve_runtime_params(
        cls,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """The acquisition bounds and, under ``chelsa_tasmax``, the climate. A release
        of CHELSA does not change, so ``force_refresh`` does not read it again."""
        from ghsci.imagery import chelsa

        p = cls.PARAMS.model_validate(params)
        region_result = upstreams["region"]
        acquisition = _upstreams.region_polygon(
            region_result, p.acquisition_region_record_ref, loader_name=cls.__name__
        )
        resolved: dict[str, Any] = {"acquisition_bounds": acquisition.bounds}
        if p.season == "chelsa_tasmax":
            region = _upstreams.region_feature(
                region_result, p.region_record_ref, loader_name=cls.__name__
            )
            resolved["monthly_tasmax"] = chelsa.kept_monthly_tasmax(
                _upstreams.decode_wkb_hex(region.geometry_wkb_hex),
                cache_dir=Path(p.fetch_cache_dir) if p.fetch_cache_dir else None,
                catalog_path=(
                    Path(p.fetch_cache_catalog_path)
                    if p.fetch_cache_catalog_path
                    else None
                ),
                cache_enabled=p.fetch_cache_enabled,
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
        reuse skips ``derive``, so a list read only there could never move the key,
        and a new scene would go unseen."""
        return cls._source(cls.PARAMS.model_validate(params), datetime.now(UTC).date())

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        from ghsci.imagery import layers
        from ghsci.imagery.read import block_store

        cls = type(self)
        p = cls.PARAMS.model_validate(ctx.params)
        acquisition = _upstreams.region_polygon(
            upstreams["region"],
            p.acquisition_region_record_ref,
            loader_name=cls.__name__,
        )
        # The runner always supplies it; a direct caller resolves it here.
        source = ctx.resolved_source or cls._source(
            cls.PARAMS.model_validate(
                cls.resolve_runtime_params(ctx.params, upstreams)
            ),
            ctx.started_at.date(),
        )
        period: list[str] = source.metadata["hot_season"]
        items: list[dict[str, Any]] = source.metadata["items"]
        scene_ids = [str(i["id"]) for i in items]
        details: dict[str, Any] = {
            "recipe_version": RECIPE_VERSION,
            "season": p.season,
            "hot_season": period,
            "scenes_found": len(items),
        }
        # facts of this run, not of the file: two windows that find the same scenes
        # share one file, and each run's feature carries its own season
        run: dict[str, Any] = {
            "period": period,
            "season": {
                "rule": p.season,
                "start_month": source.metadata["start_month"],
                "monthly_tasmax": source.metadata["monthly_tasmax"],
            },
            "scenes_found": len(items),
        }

        def batch(cached: Any, outcome: str, **more: Any) -> CuratedWriteBatch:
            return layers.layer_batch(
                ctx,
                feature_type_id=p.feature_type_id,
                type_slug=cls.TYPE,
                geometry=acquisition,
                cached=cached,
                tif=cls.tif(),
                run=run | more,
                details=details | {"outcome": outcome},
            )

        if not items:
            _LOG.warning("%s: no scene for %s to %s", cls.TYPE, *period)
            return batch(
                None,
                "no_scenes",
                reason="no_scenes",
                bands=cls.BANDS,
                scene_ids=[],
                scenes_with_clear_pixels=0,
            )

        grid = cls._grid(items, acquisition.bounds)
        key = canonical_digest(
            {
                "recipe": RECIPE_VERSION,
                "sensor": cls.SENSOR,
                "grid": grid.__dict__,
                "scenes": scene_ids,
            }
        )

        def build(staging: Path) -> dict[str, Any]:
            # each sensor on its scenes' own pixels, every block through the one store
            with block_store(ctx) as blocks:
                used = cls._composite(items, grid, staging / cls.tif(), blocks)
            return {"scenes_with_clear_pixels": used}

        cached = layers.build_layer(
            ctx,
            namespace=cls.TYPE,
            key=key,
            tif=cls.tif(),
            meta={
                "bands": cls.BANDS,
                "grid": dict(grid.__dict__),
                "layer_key": key,
                "scene_ids": scene_ids,
            },
            build=build,
            artifact_kind=f"{cls.SENSOR}_hot_season_composite",
            producer=f"ghsci.loaders.{cls.TYPE}",
            producer_version=RECIPE_VERSION,
            input_manifest={"scenes": scene_ids, "grid": grid.__dict__},
        )
        details["composite_cache"] = cached.outcome
        return batch(cached, "ok")


@source_loader(
    provider="derived",
    integration_role=LANDSAT_TYPE,
    upstream_loaders=["region"],
    transformation_steps=["derive"],
    standardized_contract="raster_v1",
    produces_feature_types=[LANDSAT_TYPE],
    parameters=HotSeasonParams,
    expectation_set=HotSeasonExpectations,
    required=False,
)
class LandsatHotSeasonLoader(_HotSeasonLayer):
    """Hot-season surface temperature and albedo as a stored layer (see the module
    docstring)."""

    TYPE = LANDSAT_TYPE
    SENSOR = "landsat"
    BANDS: ClassVar[list[str]] = ["lst_c", "albedo", "lst_c_count", "albedo_count"]

    @classmethod
    def _catalogue(cls, p: Any) -> str:
        from ghsci.imagery import planetary

        return planetary.STAC_URL

    @classmethod
    def _search(cls, p: Any, start: str, end: str) -> list[dict[str, Any]]:
        from ghsci.imagery import landsat

        return landsat.search(p.acquisition_bounds, start, end)

    @classmethod
    def _grid(
        cls, items: list[dict[str, Any]], bounds: tuple[float, float, float, float]
    ) -> Any:
        from ghsci.imagery import landsat

        return landsat.covering_grid(items, bounds)

    @classmethod
    def _composite(
        cls, items: list[dict[str, Any]], grid: Any, out: Path, blocks: Any
    ) -> int:
        from ghsci.imagery import landsat
        from ghsci.imagery.composite import build_composite

        return build_composite(
            items, grid, landsat.scene_reader(grid, blocks=blocks), out, layers=2
        )


@source_loader(
    provider="derived",
    integration_role=S2_TYPE,
    upstream_loaders=["region"],
    transformation_steps=["derive"],
    standardized_contract="raster_v1",
    produces_feature_types=[S2_TYPE],
    parameters=S2HotSeasonParams,
    expectation_set=HotSeasonExpectations,
    required=False,
)
class S2HotSeasonLoader(_HotSeasonLayer):
    """Hot-season NDVI and built-up index as a stored layer (see the module
    docstring)."""

    PARAMS = S2HotSeasonParams
    TYPE = S2_TYPE
    SENSOR = "sentinel2"
    BANDS: ClassVar[list[str]] = ["ndvi", "ndbi", "ndvi_count", "ndbi_count"]

    @classmethod
    def _catalogue(cls, p: Any) -> str:
        return str(p.stac_url)

    @classmethod
    def _search(cls, p: Any, start: str, end: str) -> list[dict[str, Any]]:
        from ghsci.imagery import sentinel2

        return sentinel2.search(
            p.stac_url,
            p.collection,
            p.acquisition_bounds,
            start,
            end,
            p.max_scene_cloud_pct,
        )

    @classmethod
    def _grid(
        cls, items: list[dict[str, Any]], bounds: tuple[float, float, float, float]
    ) -> Any:
        from ghsci.imagery import sentinel2

        return sentinel2.covering_grid(items, bounds, SENTINEL2_RES_M)

    @classmethod
    def _composite(
        cls, items: list[dict[str, Any]], grid: Any, out: Path, blocks: Any
    ) -> int:
        from ghsci.imagery import sentinel2
        from ghsci.imagery.composite import SCL_EXCLUDED, build_composite

        return build_composite(
            sentinel2.passes(items),
            grid,
            sentinel2.index_pass_on_tiles(
                grid,
                [("nir", "red"), ("swir16", "nir")],
                SCL_EXCLUDED | {_SCL_WATER},
                blocks=blocks,
            ),
            out,
            layers=2,
            reads=sentinel2.MAX_READS,
        )


__all__ = [
    "LANDSAT_TYPE",
    "RECIPE_VERSION",
    "S2_TYPE",
    "SENTINEL2_RES_M",
    "HotSeasonExpectations",
    "HotSeasonParams",
    "LandsatHotSeasonLoader",
    "S2HotSeasonLoader",
    "S2HotSeasonParams",
]
