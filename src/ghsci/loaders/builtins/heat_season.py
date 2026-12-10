"""``heat_season``: legacy's hot season, the window heat's legacy routes average over.

Legacy (``legacy:1186-1300``) takes the four consecutive months whose MODIS day
temperature is highest, over the five years before the study year, in the region, at
its grid's scale (1 km, or 100 m for a region under 25 km²), and averages its
satellite layers over those months of the study year. This loader finds that window
once and pins it: the two hot-season composites read it (their optional upstream), so
both average the same months, and a rerun reads no MODIS at all.

- ``legacy_open``: MODIS from Planetary Computer, kept per region, year and scale in
  the shared download store (``ghsci.imagery.modis.kept``);
- ``legacy_ee``: legacy's own expression on Earth Engine
  (``ghsci.imagery.heat_ee.monthly_day_max``), one request.

It writes no file: one feature, the region, whose attributes are the window, the twelve
monthly means, the scale and the method. A season that has not ended is refused: its
composites would average part of it.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from shapely import wkt

from ghsci._hashing import tagged_digest
from ghsci.domain import SourceUpdateMode
from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
    ResolvedSource,
)
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

HEAT_SEASON = "heat_season"


class HeatSeasonParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_type_id: FeatureTypeId
    """The season's feature type, which provisioning creates."""

    year: int = Field(ge=2017, le=2100)
    """The study year: the season is ranked on the five years before it."""

    method: Literal["legacy_open", "legacy_ee"]
    """Where MODIS is read: open data, or legacy's Earth Engine expression."""

    metric_crs: str
    """The project's metric CRS, where legacy measures the region's area."""

    region_record_ref: str = "project_region"
    """The unbuffered region: MODIS is averaged over it."""

    acquisition_region_record_ref: str = "project_region"
    """The buffered region (legacy's 1,600 m), for Earth Engine's geometries."""

    region_wkt: str | None = None
    """Injected by ``resolve_runtime_params``: the region (EPSG:4326)."""

    buffered_wkt: str | None = None
    """Injected by ``resolve_runtime_params``: the buffered region (EPSG:4326)."""

    scale_m: float | None = None
    """Injected by ``resolve_runtime_params``: legacy's grid side for the region."""

    fetch_cache_dir: str | None = None
    """Where ``legacy_open`` keeps the monthly means (how, not what: out of the key)."""

    fetch_cache_catalog_path: str | None = None
    """The shared artifact catalog (how, not what: out of the key)."""

    fetch_cache_enabled: bool = True
    """``DeploymentConfig.cache.enabled`` (how, not what: out of the key)."""


class HeatSeasonExpectations(ExpectationSet):
    expected_min_features: int = 1
    """Always the one feature."""


def _season_feature(result: LoaderRunResult) -> Any:
    found = [
        f for f in result.applied.get("features", []) if f.type_slug == HEAT_SEASON
    ]
    if len(found) != 1:
        raise ValueError(
            f"expected one {HEAT_SEASON} feature, found {len(found)}: "
            f"{HEAT_SEASON} did not run"
        )
    return found[0]


def window_of(result: LoaderRunResult) -> tuple[str, str]:
    """The season ``heat_season`` found: its first day and the day after its last."""
    start, end = _season_feature(result).attributes_json["window"]
    return (str(start), str(end))


def scale_of(result: LoaderRunResult) -> float:
    """Legacy's grid side ``heat_season`` found for the region."""
    return float(_season_feature(result).attributes_json["scale_m"])


@source_loader(
    provider="derived",
    integration_role=HEAT_SEASON,
    upstream_loaders=["region"],
    transformation_steps=["derive"],
    standardized_contract="raster_v1",
    produces_feature_types=[HEAT_SEASON],
    parameters=HeatSeasonParams,
    expectation_set=HeatSeasonExpectations,
    required=False,
)
class HeatSeasonLoader:
    """Legacy's hot season, pinned (see the module docstring)."""

    PARAMS = HeatSeasonParams

    @classmethod
    def resolve_runtime_params(
        cls,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """The region, its buffer and legacy's scale, which the selector needs."""
        from ghsci.imagery import legacy_heat
        from ghsci.spatial.geo import reproject

        p = cls.PARAMS.model_validate(params)
        region = _upstreams.region_polygon(
            upstreams["region"], p.region_record_ref, loader_name=cls.__name__
        )
        buffered = _upstreams.region_polygon(
            upstreams["region"],
            p.acquisition_region_record_ref,
            loader_name=cls.__name__,
        )
        metric = reproject(region, src_crs="EPSG:4326", dst_crs=p.metric_crs)
        return params | {
            "region_wkt": region.wkt,
            "buffered_wkt": buffered.wkt,
            "scale_m": legacy_heat.scale_m(metric),
        }

    @classmethod
    def _selector(cls, p: HeatSeasonParams) -> str:
        if p.region_wkt is None or p.scale_m is None:
            raise ValueError(f"{HEAT_SEASON}: the runtime parameters are not resolved")
        return tagged_digest(
            "heat_season_v1", p.method, p.year, p.metric_crs, p.scale_m, p.region_wkt
        )

    @classmethod
    def source_selector(cls, params: dict[str, Any]) -> dict[str, str]:
        return {"": cls._selector(cls.PARAMS.model_validate(params))}

    @classmethod
    def _monthly(cls, p: HeatSeasonParams) -> list[float]:
        assert p.region_wkt is not None and p.buffered_wkt is not None
        assert p.scale_m is not None
        region = wkt.loads(p.region_wkt)
        if p.method == "legacy_ee":
            from ghsci.imagery import heat_ee

            g = heat_ee.geometries(region, wkt.loads(p.buffered_wkt))
            return heat_ee.monthly_day_max(g, p.year, p.scale_m)
        from ghsci.imagery import modis
        from ghsci.imagery.ee_emulation import simplified
        from ghsci.spatial.geo import reproject

        metric = reproject(region, src_crs="EPSG:4326", dst_crs=p.metric_crs)
        return modis.kept(
            Path(p.fetch_cache_dir) if p.fetch_cache_dir else None,
            metric,
            simplified(metric),
            p.metric_crs,
            p.year,
            scale_m=p.scale_m,
        )

    @classmethod
    def _source(
        cls, p: HeatSeasonParams, today: date, pin: ResolvedSource | None
    ) -> ResolvedSource:
        """The pinned season, or the season of fresh monthly means."""
        from ghsci.imagery import modis

        if pin is not None:
            return pin
        monthly = cls._monthly(p)
        start, end = modis.season(monthly, p.year)
        if end > today.isoformat():
            raise ValueError(
                f"legacy's hot season of {p.year} runs {start} to the day before "
                f"{end}; it has not ended"
            )
        earth_engine = p.method == "legacy_ee"
        return ResolvedSource(
            source_key=cls._selector(p),
            provider="earth_engine" if earth_engine else "stac",
            source_uri=(
                "earthengine.googleapis.com/MODIS/061/MOD11A1"
                if earth_engine
                else "planetarycomputer.microsoft.com/modis-11A1-061"
            ),
            identity_sha256=tagged_digest("heat_season", start, end, monthly),
            resolved_at=datetime.now(UTC),
            metadata={"window": [start, end], "monthly": monthly, "scale_m": p.scale_m},
        )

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
        return {
            "": cls._source(
                cls.PARAMS.model_validate(params),
                datetime.now(UTC).date(),
                pinned.get(""),
            )
        }

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        cls = type(self)
        p = cls.PARAMS.model_validate(ctx.params)
        source = ctx.resolved_sources.get("")
        if source is None:  # a direct caller: resolve it here, as the runner would
            p = cls.PARAMS.model_validate(
                cls.resolve_runtime_params(ctx.params, upstreams)
            )
            source = cls._source(p, datetime.now(UTC).date(), None)
        region = _upstreams.region_polygon(
            upstreams["region"], p.region_record_ref, loader_name=cls.__name__
        )
        sentinel = FeatureWrite(
            id=feature_id_for(p.feature_type_id, ctx.source_id, HEAT_SEASON),
            feature_type_id=p.feature_type_id,
            type_slug=HEAT_SEASON,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            geometry_wkb_hex=wkb_hex(region),
            name=None,
            source_record_ref=HEAT_SEASON,
            attributes_json={
                "window": list(source.metadata["window"]),
                "monthly": list(source.metadata["monthly"]),
                "scale_m": source.metadata["scale_m"],
                "method": p.method,
            },
            valid_from=ctx.started_at,
        )
        return CuratedWriteBatch(
            features=[sentinel], details_json={"window": source.metadata["window"]}
        )


__all__ = [
    "HEAT_SEASON",
    "HeatSeasonLoader",
    "HeatSeasonParams",
    "scale_of",
    "window_of",
]
