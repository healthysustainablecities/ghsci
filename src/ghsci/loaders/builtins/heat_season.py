"""``heat_season``: legacy's hot season, the window heat's legacy routes average over.

Legacy (``legacy:1186-1300``) takes the four consecutive months whose MODIS day
temperature is highest, over the five years before the study year, in the region, at
its grid's scale (1 km, or 100 m for a region under 25 km²), and averages its
satellite layers over those months of the study year. This loader finds that window
once and pins it: the two hot-season composites read it (their optional upstream), so
both average the same months, and a rerun reads no MODIS at all.

- ``legacy_open``: MODIS from Planetary Computer, kept per region, year and scale in
  the shared download store (``ghsci.loaders._artifact_cache.kept_values``);
- ``legacy_ee``: legacy's own expression on Earth Engine
  (``ghsci.imagery.heat_ee.monthly_day_max``), one request.

It writes no file: one feature, the region, whose attributes are the window, the twelve
monthly means, the scale, the method, the metric CRS and the year. Its dependants take
all of these from it (``_legacy_study.season_params``), so the four heat loaders agree.

The year: one the project sets, refused while its season runs (its composites would
average part of it); else the latest season that has ended, up to ``default_year``
(the project's target year). The year found is kept in the pin, so a later run keeps it
until the sources are checked for updates. The metric CRS: the project's, else the
region's UTM zone.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ghsci._hashing import canonical_digest, tagged_digest
from ghsci.domain import SourceUpdateMode
from ghsci.loaders.builtins import _legacy_study, _upstreams
from ghsci.loaders.builtins._feature_ids import feature_id_for
from ghsci.loaders.builtins._geometry import wkb_hex
from ghsci.loaders.builtins._layer_roles import HEAT_SEASON
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
    ResolvedSource,
)
from ghsci.storage.ids import FeatureTypeId
from ghsci.storage.interfaces.feature import FeatureWrite

#: Bump when how the MODIS season's monthly means are read changes: their kept
#: copies are keyed by it.
_MODIS_SEASON_VERSION = "1"


class HeatSeasonParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    feature_type_id: FeatureTypeId
    """The season's feature type, which provisioning creates."""

    year: int | None = Field(default=None, ge=2017, le=2100)
    """The study year the project sets: the season is ranked on the five years
    before it. Exactly one of ``year`` and ``default_year``."""

    default_year: int | None = Field(default=None, ge=2017, le=2100)
    """Without ``year``: the latest ended season up to this year is used."""

    method: Literal["legacy_open", "legacy_ee"]
    """Where MODIS is read: open data, or legacy's Earth Engine expression."""

    metric_crs: str | None = None
    """The project's metric CRS, where legacy measures the region's area; unset, the
    region's UTM zone (filled by ``resolve_runtime_params``)."""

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

    @model_validator(mode="after")
    def _one_year(self) -> HeatSeasonParams:
        if (self.year is None) == (self.default_year is None):
            raise ValueError("set exactly one of year and default_year")
        return self


class HeatSeasonExpectations(ExpectationSet):
    expected_min_features: int = 1
    """Always the one feature."""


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
        """The region, its buffer, the metric CRS and legacy's scale, which the
        selector needs."""
        from ghsci.imagery import legacy_grid
        from ghsci.roi._geometry import resolve_metric_crs
        from ghsci.spatial.geo import reproject

        p = cls.PARAMS.model_validate(params)
        region, buffered, _ = _legacy_study.study(
            upstreams,
            region_ref=p.region_record_ref,
            buffered_ref=p.acquisition_region_record_ref,
            owner=cls.__name__,
        )
        crs = resolve_metric_crs(region, p.metric_crs)
        metric = reproject(region, src_crs="EPSG:4326", dst_crs=crs)
        return params | {
            "metric_crs": crs,
            "region_wkt": region.wkt,
            "buffered_wkt": buffered.wkt,
            "scale_m": legacy_grid.scale_m(metric),
        }

    @classmethod
    def _selector(cls, p: HeatSeasonParams) -> str:
        if p.region_wkt is None or p.scale_m is None or p.metric_crs is None:
            raise ValueError(f"{HEAT_SEASON}: the runtime parameters are not resolved")
        return tagged_digest(
            "heat_season_v2",
            p.method,
            p.year,
            p.default_year,
            p.metric_crs,
            p.scale_m,
            p.region_wkt,
        )

    @classmethod
    def source_selector(cls, params: dict[str, Any]) -> dict[str, str]:
        return {"": cls._selector(cls.PARAMS.model_validate(params))}

    @classmethod
    def _monthly(cls, p: HeatSeasonParams, year: int) -> list[float]:
        """The twelve monthly means that rank ``year``'s season."""
        assert p.region_wkt is not None and p.buffered_wkt is not None
        assert p.scale_m is not None and p.metric_crs is not None
        region, buffered = _legacy_study.regions(p, owner=cls.__name__)
        if p.method == "legacy_ee":
            from ghsci.imagery import heat_ee

            g = heat_ee.geometries(region, buffered)
            return heat_ee.monthly_day_max(g, year, p.scale_m)
        from ghsci.imagery import modis
        from ghsci.imagery.ee_emulation import simplified
        from ghsci.loaders import _artifact_cache as ac
        from ghsci.spatial.geo import reproject

        crs = p.metric_crs
        metric = reproject(region, src_crs="EPSG:4326", dst_crs=crs)
        scale_m = p.scale_m

        def read() -> list[float]:
            bbox = reproject(metric, src_crs=crs, dst_crs="EPSG:4326").bounds
            return modis.monthly_day_max(
                modis.search(bbox, year),
                metric,
                simplified(metric),
                crs,
                scale_m=scale_m,
            )

        return ac.kept_values(
            cache_dir=(
                Path(p.fetch_cache_dir) / "modis_season" if p.fetch_cache_dir else None
            ),
            catalog_path=(
                Path(p.fetch_cache_catalog_path) if p.fetch_cache_catalog_path else None
            ),
            cache_enabled=p.fetch_cache_enabled,
            key=canonical_digest(
                {
                    "modis": modis.COLLECTION,
                    "year": year,
                    "region": metric.wkb_hex,
                    "crs": crs,
                    "scale_m": scale_m,
                }
            ),
            kind="modis_monthly_day_max",
            member="monthly.json",
            producer="ghsci.loaders.heat_season",
            version=_MODIS_SEASON_VERSION,
            input_manifest={"collection": modis.COLLECTION, "year": year},
            read=read,
            count=12,
        )

    @classmethod
    def _source(
        cls, p: HeatSeasonParams, today: date, pin: ResolvedSource | None
    ) -> ResolvedSource:
        """The pinned season, or the season of fresh monthly means: of ``year``, or
        the latest ended one up to ``default_year`` (at most two steps back; a year
        whose season cannot have ended by ``today`` is not read)."""
        from ghsci.imagery import modis

        if pin is not None:
            return pin
        if p.year is not None and today < date(p.year, 1, 1):
            raise ValueError(
                f"legacy's hot season of {p.year} is ranked on MODIS through "
                f"{p.year - 1}-12-31, which has not ended by {today.isoformat()}"
            )
        if p.year is not None:
            years = [p.year]
        else:
            assert p.default_year is not None
            first = min(p.default_year, today.year)
            # no season of Y ends before Y-05-01 (four months from January at best)
            years = [y for y in range(first, first - 3, -1) if today >= date(y, 5, 1)]
        for year in years:
            monthly = cls._monthly(p, year)
            start, end = modis.season(monthly, year)
            if end <= today.isoformat():
                break
            if p.year is not None:
                raise ValueError(
                    f"legacy's hot season of {year} runs {start} to the day before "
                    f"{end}; it has not ended"
                )
        else:
            raise ValueError(
                f"no hot season up to {p.default_year} has ended by {today.isoformat()}"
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
            metadata={
                "window": [start, end],
                "monthly": monthly,
                "scale_m": p.scale_m,
                "metric_crs": p.metric_crs,
                "year": year,
            },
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
                "metric_crs": source.metadata["metric_crs"],
                "year": source.metadata["year"],
                "method": p.method,
            },
            valid_from=ctx.started_at,
        )
        return CuratedWriteBatch(
            features=[sentinel], details_json={"window": source.metadata["window"]}
        )


__all__ = ["HeatSeasonLoader", "HeatSeasonParams"]
