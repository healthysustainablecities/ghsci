"""The two hot-season layers the heat vulnerability index reads (ADR 0019).

Layer loaders (``ghsci.loaders.builtins._imagery_layers``): each composites its sensor's scenes of
``heat_season``'s window by legacy's method (``_hot_season_legacy``), keeps the
composite in the project's durable store, and emits one feature that points to it.
``UrbanHeatLoader`` names both as upstreams and only measures the files.

- ``landsat_hot_season``: Landsat 8's land surface temperature and albedo;
- ``s2_hot_season``: Sentinel-2's NDVI and built-up index.

The window and the scene ids are each loader's source (``resolve_source_with_context``)
and the project's pin. An ordinary run reuses the pinned window and scenes (and fails
with ``SourcePinUnavailable`` if a pinned scene was withdrawn): a new scene reaches the
project only through "Check for source updates", or a change of what chooses them
(``source_selector``). So an identical re-apply writes nothing and reads no pixel.

The loaders are optional, because a run of every project reads public services. If a
catalogue or the images cannot be reached, the step fails, the loader that reads the
layers is skipped, the phase succeeds with a warning, what an earlier run wrote stays
current, and the next run tries again.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import Field

from ghsci.domain import SourceUpdateMode
from ghsci.loaders.builtins import _hot_season_legacy as legacy
from ghsci.loaders.builtins._layer_roles import (
    HEAT_SEASON,
    LANDSAT_HOT_SEASON,
    S2_HOT_SEASON,
    HeatMethod,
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


class HotSeasonParams(LayerParams):
    method: HeatMethod
    """``legacy_open`` or ``legacy_ee``: legacy's composite, on its two grids
    (``_hot_season_legacy``)."""

    year: int | None = Field(default=None, ge=2017, le=2100)
    """Injected from ``heat_season``: the hot season's year."""

    region_record_ref: str = "project_region"
    """The unbuffered region."""

    metric_crs: str | None = None
    """Injected from ``heat_season``: legacy's grid's CRS."""

    window: tuple[str, str] | None = None
    """Injected from ``heat_season``: the season's window."""

    legacy_scale_m: float | None = None
    """Injected from ``heat_season``: legacy's grid side."""

    albedo_source: Literal["toa", "sr"] | None = None
    """Injected, Landsat only: top-of-atmosphere albedo (Earth Engine, or USGS with an
    account) or surface reflectance."""

    region_wkt: str | None = None
    """Injected: the region (EPSG:4326)."""

    buffered_wkt: str | None = None
    """Injected: the buffered region (EPSG:4326)."""


class S2HotSeasonParams(HotSeasonParams, Sentinel2Search):
    """The season's parameters and the Sentinel-2 search's."""


class HotSeasonExpectations(ExpectationSet):
    expected_min_features: int = 1
    """Always the one feature, with or without a file."""


class _HotSeasonLayer:
    """What the two loaders share; a loader states its sensor's catalogue and search
    (legacy's build and feature: ``_hot_season_legacy``)."""

    PARAMS: ClassVar[type[HotSeasonParams]] = HotSeasonParams
    TYPE: ClassVar[str]
    #: Names the sensor in the composite's key and file, as before the layers.
    SENSOR: ClassVar[str]
    #: The panel's name for this source in ``SourcePinUnavailable``.
    DATASET: ClassVar[str]

    @classmethod
    def _catalogue(cls, p: Any) -> str:
        """The STAC API the scenes are searched in."""
        raise NotImplementedError

    @classmethod
    def _search(cls, p: Any, start: str, end: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    @classmethod
    def _by_id(cls, p: Any, ids: list[str]) -> list[dict[str, Any]]:
        """The scenes ``ids`` names, in that order; a withdrawn one is absent."""
        raise NotImplementedError

    @classmethod
    def _items(cls, p: Any, ids: list[str]) -> list[dict[str, Any]]:
        """The STAC items of ``ids``; ``SourcePinUnavailable`` if one is gone."""
        items = cls._by_id(p, ids)
        require_held(cls.DATASET, ids, (str(i["id"]) for i in items))
        return items

    @classmethod
    def resolve_runtime_params(
        cls,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """``heat_season``'s window, year, CRS and scale, and the regions."""
        return legacy.runtime(cls, params, upstreams)

    @classmethod
    def source_selector(cls, params: dict[str, Any]) -> dict[str, str]:
        return {"": legacy.selector(cls, cls.PARAMS.model_validate(params))}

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
        """The project's pinned window and scenes (``pinned[""]``), or a fresh search
        when there is no pin (a first run, a changed selector, or an update check)."""
        return {
            "": legacy.source(cls, cls.PARAMS.model_validate(params), pinned.get(""))
        }

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        cls = type(self)
        p = cls.PARAMS.model_validate(ctx.params)
        # The runner always supplies it (on resolved parameters); a direct caller
        # resolves both here.
        source = ctx.resolved_sources.get("")
        if source is None:
            p = cls.PARAMS.model_validate(
                cls.resolve_runtime_params(ctx.params, upstreams)
            )
            source = legacy.source(cls, p, None)
        return legacy.derive(cls, ctx, p, upstreams, source)


@source_loader(
    provider="derived",
    integration_role=LANDSAT_HOT_SEASON,
    upstream_loaders=["region", HEAT_SEASON],
    transformation_steps=["derive"],
    standardized_contract="raster_v1",
    produces_feature_types=[LANDSAT_HOT_SEASON],
    parameters=HotSeasonParams,
    expectation_set=HotSeasonExpectations,
    required=False,
)
class LandsatHotSeasonLoader(_HotSeasonLayer):
    """Hot-season surface temperature and albedo as a stored layer (see the module
    docstring)."""

    TYPE = LANDSAT_HOT_SEASON
    SENSOR = "landsat"
    DATASET = "Landsat images, hot season"

    @classmethod
    def _catalogue(cls, p: Any) -> str:
        from ghsci.imagery import planetary

        return planetary.STAC_URL

    @classmethod
    def _search(cls, p: Any, start: str, end: str) -> list[dict[str, Any]]:
        from ghsci.imagery import landsat

        return landsat.search(p.acquisition_bounds, start, end)

    @classmethod
    def _by_id(cls, p: Any, ids: list[str]) -> list[dict[str, Any]]:
        from ghsci.imagery import landsat

        return landsat.items_by_id(ids)


@source_loader(
    provider="derived",
    integration_role=S2_HOT_SEASON,
    upstream_loaders=["region", HEAT_SEASON],
    transformation_steps=["derive"],
    standardized_contract="raster_v1",
    produces_feature_types=[S2_HOT_SEASON],
    parameters=S2HotSeasonParams,
    expectation_set=HotSeasonExpectations,
    required=False,
)
class S2HotSeasonLoader(_HotSeasonLayer):
    """Hot-season NDVI and built-up index as a stored layer (see the module
    docstring)."""

    PARAMS = S2HotSeasonParams
    TYPE = S2_HOT_SEASON
    SENSOR = "sentinel2"
    DATASET = "Sentinel-2 images, hot season"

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
    def _by_id(cls, p: Any, ids: list[str]) -> list[dict[str, Any]]:
        from ghsci.imagery import sentinel2

        return sentinel2.items_by_id(p.stac_url, p.collection, ids)


__all__ = [
    "HotSeasonParams",
    "LandsatHotSeasonLoader",
    "S2HotSeasonLoader",
]
