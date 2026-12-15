"""GreennessLoader: green space measured on the year's NDVI layer.

ADR 0019. The annual Sentinel-2 composite is built and kept by ``NdviYearLoader``
(``ndvi_year.py``), a layer loader this one names as an upstream. This loader reads
no scene and builds nothing: it measures the layer's file on the project's features.
The layer says which method built it; under the Earth Engine methods the zonal
means are legacy's own (``ghsci.imagery.green_ee.centre_means``).

Values (``reviewed``: coverage-weighted means over valid pixels, exactextract), layers
on the grid (ADR 0028) and observations elsewhere:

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

A layer with no file (no scene that year), or no clear pixel on any open space, cell
or the region (the custom areas never decide it), is not an error: the loader writes
no value, retires what an earlier run wrote (every ``green_share``, the
areas' included, with or without ``custom_areas``), and records why in the run's
details, and the indicators that need them are not scheduled.

The loader is optional, as its layer is. If the imagery cannot be reached the layer
loader fails and this one is skipped: the phase succeeds with a warning, what an
earlier run wrote stays current, and the next run tries again.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from ghsci.loaders.builtins import _upstreams
from ghsci.loaders.builtins._layer_roles import NDVI_YEAR
from ghsci.loaders.builtins.open_space import PUBLIC_GEOMETRY_KEY
from ghsci.loaders.decorator import source_loader
from ghsci.loaders.result import LoaderRunResult
from ghsci.loaders.types import (
    CuratedWriteBatch,
    ExpectationSet,
    LoaderContext,
)
from ghsci.storage.grid_layers import GridLayerWrite
from ghsci.storage.interfaces.observation import ObservationWrite

_LOG = logging.getLogger(__name__)

#: Every ``(feature type, attribute key)`` the loader writes, rows and layers.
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
    """What the extraction itself needs. The method, the year and everything about
    the scenes are ``NdviYearLoader``'s; this loader reads them from the layer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    region_record_ref: str = "project_region"
    """The unbuffered region: its ``green_share``."""

    ndvi_threshold: float = Field(default=0.2, ge=-1, le=1)
    """NDVI at or above which a pixel counts as green (published 0.2)."""


class GreennessExpectations(ExpectationSet):
    expected_min_observations: int = 0
    """``0``: a year with no clear scene writes none (see the module docstring)."""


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
    upstream_loaders=["region", "raster_grid", "open_space", NDVI_YEAR],
    optional_upstream_loaders=["custom_areas"],
    transformation_steps=["derive"],
    standardized_contract="raster_v1",
    produces_observation_keys=list(OBSERVATION_KEYS),
    parameters=GreennessLoaderParams,
    expectation_set=GreennessExpectations,
    required=False,
)
class GreennessLoader:
    """The year's NDVI layer measured on open spaces, the grid, the region and custom
    areas (see the module docstring)."""

    def derive(
        self, ctx: LoaderContext, upstreams: dict[str, Any]
    ) -> CuratedWriteBatch:
        from ghsci.imagery.layers import Layer
        from ghsci.settings.green_space import EARTH_ENGINE_METHODS

        p = GreennessLoaderParams.model_validate(ctx.params)
        region_result: LoaderRunResult = upstreams["region"]
        region = _upstreams.region_feature(
            region_result, p.region_record_ref, loader_name="GreennessLoader"
        )
        layer = Layer.from_upstream(upstreams[NDVI_YEAR], NDVI_YEAR)
        legacy = layer.meta["method"] in EARTH_ENGINE_METHODS
        # the year the layer was built for, as lineage has always written it
        year = int(layer.period[0][:4])
        details: dict[str, Any] = {
            "method": layer.meta["method"],
            "year": year,
            "scenes_found": layer.meta["scenes_found"],
        }
        composite, key = layer.path, layer.key
        if composite is None or key is None:
            # the layer loader has said so in the log
            return _nothing_found(details, "no_scenes")
        details |= {
            "crs": layer.meta["grid"]["crs"],
            "resolution_m": layer.meta["grid"]["res"],
            "scene_ids": layer.meta["scene_ids"],
            "scenes_with_clear_pixels": layer.meta["scenes_with_clear_pixels"],
        }

        spaces = [
            f
            for f in upstreams["open_space"].applied.get("features", [])
            if f.type_slug == "open_space"
        ]
        cells = _upstreams.grid_cells(upstreams["raster_grid"])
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
        if legacy:
            from ghsci.imagery.green_ee import centre_means as zonal
        else:
            zonal = _zonal_means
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
        details["clear_observations_median"] = _clear_median(layer.count("ndvi"))
        # the areas never decide it: with or without them, the same outcome
        if not np.isfinite(stats["ndvi"][: len(targets) - len(areas)]).any():
            _LOG.warning("greenness: no clear pixel over the region in %s", year)
            return _nothing_found(details, "no_clear_pixel")

        lineage = {"year": year, "composite": key[:16]}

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
                lineage_json=lineage,
            )

        cell_ids = _upstreams.grid_cell_ids(upstreams["raster_grid"])
        on_cells = slice(len(spaces), len(spaces) + len(cells))

        def layer_of(attribute: str, stat: str, unit: str) -> GridLayerWrite:
            values = stats[stat][on_cells]
            return GridLayerWrite(
                attribute_key=attribute,
                unit=unit,
                lineage_json=lineage,
                source_id=ctx.source_id,
                ingestion_run_id=ctx.ingestion_run_id,
                feature_ids=cell_ids,
                values=np.where(np.isfinite(values), values, np.nan),
            )

        out: list[ObservationWrite] = []
        # the squares, in between, are the layers below
        for i in (*range(on_cells.start), *range(on_cells.stop, len(targets))):
            f = targets[i]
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
            elif f.type_slug == "custom_area":
                out.append(obs(f, "green_share", green, "fraction"))
            elif f.type_slug == "region":
                out += [
                    obs(f, "ndvi_mean", ndvi, "NDVI"),
                    obs(f, "green_share", green, "fraction"),
                ]
        # the file is the layer loader's to declare and to keep
        return CuratedWriteBatch(
            observations=out,
            grid_layers=[
                layer_of("ndvi_mean", "ndvi", "NDVI"),
                layer_of("green_share", "green", "fraction"),
            ],
            details_json=details | {"outcome": "ok"},
        )


def _nothing_found(details: dict[str, Any], outcome: str) -> CuratedWriteBatch:
    """No value, and none left of an earlier run: they sit on features other loaders
    keep, so an empty batch would leave them current. Every ``green_share`` goes, the
    areas' included."""
    return CuratedWriteBatch(
        retired_observation_scopes=list(OBSERVATION_SCOPES),
        details_json=details | {"outcome": outcome},
    )


def _clear_median(count: np.ndarray) -> float | None:
    """Median clear observations per pixel that has any (a cloudiness diagnostic)."""
    seen = count[count > 0]
    return float(np.median(seen)) if seen.size else None


__all__ = [
    "OBSERVATION_KEYS",
    "OBSERVATION_SCOPES",
    "GreennessExpectations",
    "GreennessLoader",
    "GreennessLoaderParams",
]
