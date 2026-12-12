"""UrbanHeatLoader: the heat vulnerability index by legacy's method (ADR 0019, 0025).

Legacy's index (branch ``earth-engine``) on legacy's grids, by one of two methods
(``_urban_heat_legacy``):

- ``legacy_ee``: legacy's expressions on Earth Engine, the default;
- ``legacy_open``: the same method on open data (Planetary Computer's Landsat 8, Earth
  Search's Sentinel-2, WorldPop, the deployment's GRDI copy, Demuzere et al.'s zone map).

The season is ``heat_season``'s; the two hot-season layers (``hot_season``) are its
composites. The loader writes on the project's grid cells legacy's ten inputs (``lst_c``,
``albedo``, ``ndvi_hot``, ``ndbi``, ``lcz_rank``, ``pop_density``, ``popv_pct``,
``cdr``, ``shdi``, ``imr``), the land share and legacy's five results
(``LEGACY_RESULT_KEYS``), and on the unbuffered region ``hot_season_start`` and
``hot_season_end``. A key not written retires what an earlier run wrote for it.

The loader's own inputs are its sources (``resolve_source_with_context``), one part
each, and the project's pins. An ordinary run reads what is pinned and fails with
``SourcePinUnavailable`` if that is gone; a newer input reaches the project only through
"Check for source updates".

The loader is optional, because a run of every project reads public services. If a
layer loader failed, this step is skipped; if an input cannot be reached, it fails.
Either way the phase succeeds with a warning, what an earlier run wrote stays current,
and the next run tries again.
"""

from __future__ import annotations

import logging
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from ghsci._hashing import tagged_digest
from ghsci.domain import SourceUpdateMode
from ghsci.loaders.builtins import (
    _age_structure,
    _grdi,
    _legacy_study,
    _upstreams,
    _urban_heat_legacy,
)
from ghsci.loaders.builtins._heat_keys import INPUT_COLUMNS, LEGACY_RESULT_KEYS
from ghsci.loaders.builtins._layer_roles import (
    HEAT_SEASON,
    LANDSAT_HOT_SEASON,
    S2_HOT_SEASON,
    HeatMethod,
)
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.pins import URBAN_HEAT_DATASETS, SourcePinUnavailable
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
    ResolvedSource,
)
from ghsci.storage.interfaces.observation import ObservationWrite

_LOG = logging.getLogger(__name__)

_SEASON_KEYS = ("hot_season_start", "hot_season_end")
_CELL_KEYS = tuple(key for key, _ in INPUT_COLUMNS.values())
_RESULT_KEYS = tuple(LEGACY_RESULT_KEYS.values())
OBSERVATION_KEYS = (*_CELL_KEYS, *_RESULT_KEYS, *_SEASON_KEYS)

#: The source parts, and the names the Data page credits them by.
_GRDI, _LCZ = "grdi", "lcz"


class UrbanHeatLoaderParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    method: HeatMethod
    """``legacy_ee`` (Earth Engine) or ``legacy_open`` (open data)."""

    year: int | None = Field(default=None, ge=2017, le=2100)
    """Injected from ``heat_season``: the season's year, the age structure's."""

    metric_crs: str | None = None
    """Injected from ``heat_season``: legacy's grids' CRS."""

    region_record_ref: str = "project_region"
    """The unbuffered region: the hot season's observations are written on it."""

    acquisition_region_record_ref: str = "project_region"
    """The region the layers cover (the buffered one when a buffer is set): the
    squares, the age structure and the deprivation index are read over it."""

    age_countries: list[str] | None = None
    """Injected by ``resolve_runtime_params``: the countries the acquisition region
    reaches, whose age structure is read."""

    fetch_cache_dir: str | None = None
    """Injected by the resolver: the shared download store's root, where WorldPop's
    files are kept (how they are read, not what: out of the reuse key). Without it
    the source is checked in a temporary folder and ``derive`` downloads again."""

    window: tuple[str, str] | None = None
    """Injected: ``heat_season``'s window."""

    legacy_scale_m: float | None = None
    """Injected: legacy's grid side, ``heat_season``'s."""

    region_wkt: str | None = None
    """Injected: the unbuffered region (EPSG:4326)."""

    buffered_wkt: str | None = None
    """Injected: the acquisition region (EPSG:4326)."""

    buffer_m: float | None = None
    """Injected: the region's buffer (metres), 0 without one."""

    population_sha256: str | None = None
    """Injected: the digest of the population raster the grid
    read in this apply. Legacy reads population density from a raster; heat reads the
    grid's, so a raster whose bytes changed under identical grid rows re-keys heat."""


class UrbanHeatExpectations(ExpectationSet):
    expected_min_observations: int = 0
    """``0``: a season with no clear scene and no population writes none."""


def _grdi_source(
    selector: str, year: int, pin: ResolvedSource | None
) -> ResolvedSource:
    """The deployment's GRDI copy, by its files' SHA-256 (``_grdi.read`` checks the
    bytes against them), or that it has none. A pin of no copy stays so when one is
    put there later; a pinned copy that is gone fails by name."""
    missing = _grdi.missing_files(_grdi.directory())
    absent = tagged_digest("grdi_absent", year)
    current = (
        absent
        if missing
        else tagged_digest("grdi", _grdi.VERSION, [d for _, d in _grdi.LAYERS.values()])
    )
    if pin is not None:
        if pin.identity_sha256 not in (absent, current):
            raise SourcePinUnavailable(
                URBAN_HEAT_DATASETS[_GRDI],
                "the copy this project was prepared from is no longer on this "
                f"deployment (missing: {', '.join(missing) or 'none, but it differs'})",
            )
        return pin
    return ResolvedSource(
        source_key=selector,
        provider="local",
        source_uri=str(_grdi.directory()),
        identity_sha256=current,
        resolved_at=datetime.now(UTC),
        metadata={"missing_files": missing},
    )


def _lcz_source(selector: str) -> ResolvedSource:
    """The zone map: a published Zenodo file never changes, so its address names its
    bytes, and nothing is read to resolve it."""
    from ghsci.imagery import lcz

    return ResolvedSource(
        source_key=selector,
        provider="zenodo",
        source_uri=lcz.URL,
        identity_sha256=tagged_digest("lcz_map", lcz.URL, lcz.VERSION),
        resolved_at=datetime.now(UTC),
        metadata={"version": lcz.VERSION},
    )


@source_loader(
    provider="derived",
    integration_role="urban_heat",
    upstream_loaders=[
        "region",
        "raster_grid",
        HEAT_SEASON,
        LANDSAT_HOT_SEASON,
        S2_HOT_SEASON,
    ],
    transformation_steps=["derive"],
    standardized_contract="raster_v1",
    produces_observation_keys=list(OBSERVATION_KEYS),
    parameters=UrbanHeatLoaderParams,
    expectation_set=UrbanHeatExpectations,
    required=False,
)
class UrbanHeatLoader:
    """The heat index's satellite and population inputs as observations on grid cells
    and the region (see the module docstring)."""

    @classmethod
    def resolve_runtime_params(
        cls,
        params: dict[str, Any],
        upstreams: dict[str, Any],
        *,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """The countries the acquisition region reaches: they choose WorldPop's
        files, so the selector names them. Nothing is downloaded here."""
        from ghsci.loaders.builtins._population_countries import countries_reaching

        p = UrbanHeatLoaderParams.model_validate(params)
        acquisition = _upstreams.region_polygon(
            upstreams["region"],
            p.acquisition_region_record_ref,
            loader_name="UrbanHeatLoader",
        )
        params = params | {"age_countries": countries_reaching(acquisition)}
        return _urban_heat_legacy.runtime(p, params, upstreams)

    @classmethod
    def source_selector(cls, params: dict[str, Any]) -> dict[str, str]:
        """What chooses each input's files, with the revision of how they are
        fetched."""
        return _urban_heat_legacy.selectors(
            UrbanHeatLoaderParams.model_validate(params)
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
        """The pinned inputs, checked to be still there as they were, or (no pin,
        or an update check) the ones there now: reuse skips ``derive``, so what it
        reads is decided here. An update check downloads WorldPop's files again."""
        p = UrbanHeatLoaderParams.model_validate(params)
        if p.method == "legacy_ee":
            return _urban_heat_legacy.ee_sources(p, pinned)
        selectors = cls.source_selector(params)

        def ages(base: Path, catalog: Path | None) -> dict[str, ResolvedSource]:
            files = _age_structure.country_files(
                p.age_countries,
                _legacy_study.year_of(p, owner="UrbanHeatLoader"),
                base,
                cache_catalog_path=catalog,
                cache_enabled=cache_enabled,
                force=source_update_mode != "use_available",
                pinned=pinned,
            )
            return {
                _age_structure.part(iso3): _age_structure.source(
                    selectors[_age_structure.part(iso3)],
                    _legacy_study.year_of(p, owner="UrbanHeatLoader"),
                    iso3,
                    pinned.get(_age_structure.part(iso3)),
                    bands,
                )
                for iso3, bands in files.items()
            }

        if p.fetch_cache_dir is None or not cache_enabled:
            # nowhere to keep them (the cache off writes nothing to the shared
            # store): checked here, and downloaded again by derive
            with tempfile.TemporaryDirectory() as tmp:
                age_sources = ages(Path(tmp), None)
        else:
            age_sources = ages(
                Path(p.fetch_cache_dir) / _age_structure.NAMESPACE, cache_catalog_path
            )
        found = {
            _GRDI: _grdi_source(
                selectors[_GRDI],
                _legacy_study.year_of(p, owner="UrbanHeatLoader"),
                pinned.get(_GRDI),
            ),
            _LCZ: pinned.get(_LCZ) or _lcz_source(selectors[_LCZ]),
            **age_sources,
        }
        if p.method == "legacy_open":
            found["water"] = _urban_heat_legacy.water_source(
                p,
                pinned.get("water"),
                cache_catalog_path=cache_catalog_path,
                cache_enabled=cache_enabled,
                force=source_update_mode != "use_available",
            )
        return found

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:

        from ghsci.loaders import _artifact_cache as ac

        params, sources = ctx.params, ctx.resolved_sources
        if not sources:
            # the runner always resolves them; a direct caller does so here
            params = self.resolve_runtime_params(
                params
                | {
                    "fetch_cache_dir": str(
                        ac.durable_base(ctx, _age_structure.NAMESPACE, tier=1).parent
                    )
                },
                upstreams,
            )
            sources = self.resolve_source_with_context(
                params,
                cache_catalog_path=ctx.cache_catalog_path,
                cache_enabled=ctx.cache_enabled,
                source_update_mode=ctx.source_update_mode,
                pinned={},
            )
        p = UrbanHeatLoaderParams.model_validate(params)
        region_result: LoaderRunResult = upstreams["region"]
        region = _upstreams.region_feature(
            region_result, p.region_record_ref, loader_name="UrbanHeatLoader"
        )
        details: dict[str, Any] = {}
        columns = _urban_heat_legacy.derive(ctx, p, upstreams, sources, details)
        return _batch(ctx, region, upstreams, columns, details, details["hot_season"])


def _batch(
    ctx: LoaderContext,
    region: Any,
    upstreams: dict[str, Any],
    columns: dict[str, tuple[str, np.ndarray]],
    details: dict[str, Any],
    season: list[str],
) -> CuratedWriteBatch:
    """The season on the region and each column (its unit and per-cell values, in
    the raster grid's order) on the cells; every cell key not written retired."""
    cells = _upstreams.grid_cells(upstreams["raster_grid"])

    def obs(feature: Any, attribute: str, **value: Any) -> ObservationWrite:
        return ObservationWrite(
            feature_id=feature.id,
            source_id=ctx.source_id,
            ingestion_run_id=ctx.ingestion_run_id,
            attribute_key=attribute,
            valid_from=ctx.started_at,
            lineage_json={"hot_season": season},
            **value,
        )

    out = [
        obs(region, key, value_type="text", value_text=day)
        for key, day in zip(_SEASON_KEYS, season, strict=True)
    ]
    written = []
    for key, (unit, values) in columns.items():
        if not np.isfinite(values).any():
            continue
        written.append(key)
        out += [
            obs(
                cell,
                key,
                value_type="numeric",
                value_numeric=float(value) if np.isfinite(value) else None,
                quality_flag="ok" if np.isfinite(value) else "null",
                unit=unit,
            )
            for cell, value in zip(cells, values, strict=True)
        ]
    # these rows sit on features other loaders keep: an unwritten key would otherwise
    # stay current from an earlier run, and keep its indicators scheduled; each
    # method's keys the other does not write go the same way
    return CuratedWriteBatch(
        observations=out,
        retired_observation_scopes=[
            ("grid_cell", key)
            for key in (*_CELL_KEYS, *_RESULT_KEYS)
            if key not in written
        ],
        details_json=details | {"keys_written": written},
    )


__all__ = [
    "OBSERVATION_KEYS",
    "UrbanHeatExpectations",
    "UrbanHeatLoader",
    "UrbanHeatLoaderParams",
]
