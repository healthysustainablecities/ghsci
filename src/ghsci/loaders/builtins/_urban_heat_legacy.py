"""The heat loader under heat's legacy methods (``legacy_open``, ``legacy_ee``,
ADR 0019): legacy's inputs on legacy's two grids, its arithmetic, and its results on the
project's cells.

The season and the four satellite layers are ``heat_season``'s and the two composites'
(``_hot_season_legacy``), read from their files on legacy's grids; the loader refuses
composites built for another season or grid. Heat's other inputs come from
``ghsci.imagery.heat_inputs`` per route; population from the project's own layer
(``ghsci.imagery.legacy_heat_inputs``). ``ghsci.imagery.legacy_heat_index`` turns them
into scores, sub-indices, the index and its classes. A project cell then takes the
coverage-weighted mean of the legacy cells it touches, and for the class and the climate
zone the one covering most of it.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely

from ghsci.loaders.builtins import _legacy_study
from ghsci.loaders.builtins._heat_keys import (
    INPUT_COLUMNS,
    LEGACY_RESULT_KEYS,
)
from ghsci.loaders.builtins._layer_roles import LANDSAT_HOT_SEASON, S2_HOT_SEASON
from ghsci.loaders.pins import URBAN_HEAT_DATASETS, SourcePinUnavailable, require_held

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ghsci.imagery.ee_emulation import Layer, Points
    from ghsci.imagery.heat_inputs import Inputs
    from ghsci.imagery.legacy_heat_index import Index
    from ghsci.loaders.builtins._imagery_layers import Layer as LayerFile
    from ghsci.loaders.builtins.urban_heat import UrbanHeatLoaderParams
    from ghsci.loaders.types import LoaderContext, ResolvedSource

_RESULT_UNITS = {"guhvi_class": "index"}
#: Taken to a project cell as the value covering most of it, not as a mean.
_BY_MAJORITY = ("lcz", "guhvi_class")
_OWNER = "UrbanHeatLoader"
_COMPOSITES = (LANDSAT_HOT_SEASON, S2_HOT_SEASON)
_NO_INDEX = (
    "no {missing} for the region: legacy writes no adaptive capability, index or "
    "class without it"
)


def runtime(
    p: UrbanHeatLoaderParams, params: dict[str, Any], upstreams: dict[str, Any]
) -> dict[str, Any]:
    """``heat_season``'s window and scale, the region and its buffer: refused without
    ``heat_season`` or a metric CRS, as the composites refuse."""

    season = _legacy_study.season_params(upstreams, method=p.method, owner="urban_heat")
    region, buffered, buffer_m = _legacy_study.study(
        upstreams,
        region_ref=p.region_record_ref,
        buffered_ref=p.acquisition_region_record_ref,
        owner=_OWNER,
    )
    return (
        params
        | season
        | {
            "region_wkt": region.wkt,
            "buffered_wkt": buffered.wkt,
            "buffer_m": buffer_m,
            "population_sha256": upstreams["raster_grid"].source_content_sha256,
        }
    )


def selectors(p: UrbanHeatLoaderParams) -> dict[str, str]:
    """What chooses heat's own inputs under a legacy method: each holds the method
    and legacy's scale. Under ``legacy_ee`` the collections are named by what they
    hold over the buffer's bounds."""
    from ghsci._hashing import tagged_digest
    from ghsci.imagery import lcz
    from ghsci.loaders.builtins import _age_structure, _grdi
    from ghsci.loaders.builtins._legacy_heat_files import WATER_URL

    how = (p.method, p.legacy_scale_m)
    if p.method == "legacy_ee":
        from ghsci.imagery import heat_ee

        bounds = [float(b) for b in _legacy_study.regions(p, owner=_OWNER)[1].bounds]
        return {
            "heat_assets": tagged_digest(
                "urban_heat_heat_assets_legacy_v1", sorted(heat_ee.ASSETS.items()), *how
            ),
            "lcz": tagged_digest("urban_heat_lcz_legacy_v1", heat_ee.LCZ, bounds, *how),
            "age_structure": tagged_digest(
                "urban_heat_age_structure_legacy_v1", heat_ee.WORLDPOP, bounds, *how
            ),
        }
    if p.age_countries is None:
        raise ValueError("UrbanHeatLoader: resolve_runtime_params must run first")
    season_year = _legacy_study.year_of(p, owner=_OWNER)
    year = min(season_year, _age_structure.LAST_YEAR)
    return {
        "grdi": tagged_digest(
            "urban_heat_grdi_legacy_v1", _grdi.VERSION, season_year, *how
        ),
        "lcz": tagged_digest("urban_heat_lcz_legacy_v1", lcz.URL, lcz.VERSION, *how),
        **{
            f"age_structure/{iso3}": tagged_digest(
                "urban_heat_age_structure_legacy_v1",
                _age_structure.URL,
                _age_structure.TOTAL_URL,
                _age_structure.RELEASE,
                year,
                iso3,
                *how,
            )
            for iso3 in p.age_countries
        },
        "water": tagged_digest("urban_heat_water_legacy_v1", WATER_URL, *how),
    }


def _resolved(
    key: str,
    uri: str,
    identity: str,
    provider: str,
    content_sha256: str | None = None,
    **metadata: Any,
) -> ResolvedSource:
    from datetime import UTC, datetime

    from ghsci.loaders.types import ResolvedSource

    return ResolvedSource(
        source_key=key,
        provider=provider,
        source_uri=uri,
        identity_sha256=identity,
        content_sha256=content_sha256,
        resolved_at=datetime.now(UTC),
        metadata=metadata,
    )


def ee_sources(
    p: UrbanHeatLoaderParams, pinned: Mapping[str, ResolvedSource]
) -> dict[str, ResolvedSource]:
    """``legacy_ee``'s pins: the assets' update times and each collection's image ids.
    A pinned part reads nothing; ``derive`` checks it is still served."""
    from ghsci._hashing import tagged_digest
    from ghsci.imagery import heat_ee

    keys = selectors(p)
    found = {part: pin for part, pin in pinned.items() if part in keys}
    if set(found) == set(keys):
        return found
    g = heat_ee.geometries(*_legacy_study.regions(p, owner=_OWNER))
    if "heat_assets" not in found:
        versions = heat_ee.asset_versions()
        found["heat_assets"] = _resolved(
            keys["heat_assets"],
            "earthengine.googleapis.com",
            tagged_digest("guhvi_assets", versions),
            "earth_engine",
            versions=versions,
        )
    for part, name in (("lcz", "lcz"), ("age_structure", "worldpop")):
        if part not in found:
            ids = heat_ee.collection_ids(name, g)  # type: ignore[arg-type]
            found[part] = _resolved(
                keys[part],
                heat_ee.LCZ if name == "lcz" else heat_ee.WORLDPOP,
                tagged_digest(f"{name}_images", ids),
                "earth_engine",
                ids=ids,
            )
    return found


def water_source(
    p: UrbanHeatLoaderParams,
    pin: ResolvedSource | None,
    *,
    cache_catalog_path: Path | None,
    cache_enabled: bool,
    force: bool,
) -> ResolvedSource:
    """``legacy_open``'s water polygons, by the kept download's identity. A pin
    downloads nothing here; ``derive`` checks the kept file is still the pinned one.
    A pin made before pins named the file's own hash gains it from that file."""
    from ghsci.loaders.builtins import _legacy_heat_files as files

    if pin is not None:
        if pin.content_sha256 is None and p.fetch_cache_dir is not None:
            kept = files.kept_water_polygons(
                Path(p.fetch_cache_dir) / files.KIND,
                cache_enabled=cache_enabled,
                cache_catalog_path=cache_catalog_path,
            )
            if kept and files.identity_of(*kept)[1] == pin.identity_sha256:
                content = files.content_sha256_of(kept[0])
                return pin.model_copy(update={"content_sha256": content})
        return pin
    if p.fetch_cache_dir is None or not cache_enabled:
        raise ValueError(
            "urban_heat under legacy_open keeps the water polygons (864 MB) in the "
            "shared download store, and this run has none; turn the deployment's "
            "download store on (cache.enabled, GHSCI_CACHE__ENABLED)"
        )
    path, day = files.water_polygons_at(
        Path(p.fetch_cache_dir) / files.KIND,
        cache_enabled=cache_enabled,
        cache_catalog_path=cache_catalog_path,
        force=force,
    )
    return _resolved(
        selectors(p)["water"],
        files.WATER_URL,
        files.identity_of(path, day)[1],
        "osmdata",
        # The kept zip's own hash: what holds it against the store's size budget.
        content_sha256=files.content_sha256_of(path),
        downloaded_on=day,
    )


@dataclass(frozen=True, eq=False)
class LegacyRun:
    """Legacy's inputs and results on its own two grids, in ``metric_crs``, before they
    go on the project's cells."""

    metric_crs: str
    grids: dict[str, Points]
    region_m: Any
    buffer_m: Any
    layers: dict[str, dict[str, Layer]]
    land: np.ndarray
    index: Index


def _composites(
    p: UrbanHeatLoaderParams, upstreams: dict[str, Any], points: dict[str, Points]
) -> dict[str, LayerFile]:
    """The two composites, refused when built for another season or other grids than
    this run's: a drift is a bug or a stale layer, never resampled."""
    from ghsci.imagery import legacy_grid
    from ghsci.loaders.builtins._imagery_layers import Layer as LayerFile

    found = {}
    for role in _COMPOSITES:
        layer = LayerFile.from_upstream(upstreams[role], role)
        if layer.meta.get("method") != p.method:
            raise ValueError(
                f"{role} was built under {layer.meta.get('method')}, not "
                f"{p.method}: run it again under {p.method}"
            )
        if list(layer.period) != list(p.window or ()):
            raise ValueError(
                f"{role} was built for the season {layer.period}, not heat_season's "
                f"{list(p.window or ())}: run it again"
            )
        for name, grid in points.items():
            if layer.meta.get("grid", {}).get(name) != dict(
                legacy_grid.grid_of(grid).__dict__
            ):
                raise ValueError(
                    f"{role} was built on another {name} grid than legacy's for this "
                    "region and scale: run it again"
                )
        found[role] = layer
    return found


def _open(
    ctx: LoaderContext,
    p: UrbanHeatLoaderParams,
    sources: dict[str, ResolvedSource],
    points: dict[str, Points],
    region_m: Any,
    details: dict[str, Any],
) -> Inputs:
    from ghsci.imagery import heat_inputs
    from ghsci.loaders.builtins import _age_structure, _grdi
    from ghsci.loaders.builtins._legacy_heat_files import water_identity

    region, buffered = _legacy_study.regions(p, owner=_OWNER)
    ages, details["worldpop"] = _age_structure.read(
        ctx,
        p.age_countries,
        _legacy_study.year_of(p, owner=_OWNER),
        sources,
        buffered,
    )
    missing = sources["grdi"].metadata["missing_files"]
    details["grdi"] = {"version": _grdi.VERSION, "missing_files": missing}
    grdi = (
        None
        if missing
        else {key: _grdi.verified(_grdi.directory(), key) for key in _grdi.LAYERS}
    )
    water, identity = water_identity(ctx)
    if identity != sources["water"].identity_sha256:
        raise SourcePinUnavailable(
            URBAN_HEAT_DATASETS["water"],
            "the copy this project was prepared from was downloaded again since",
        )
    return heat_inputs.open_inputs(
        points,
        region_m,
        float(region.centroid.x),
        ages=ages,
        grdi=grdi,
        water=water,
    )


def _earth_engine(
    p: UrbanHeatLoaderParams,
    sources: dict[str, ResolvedSource],
    points: dict[str, Points],
    region_m: Any,
    composites: dict[str, LayerFile],
) -> Inputs:
    from ghsci.imagery import heat_ee, heat_inputs

    g = heat_ee.geometries(*_legacy_study.regions(p, owner=_OWNER))
    if heat_ee.asset_versions() != sources["heat_assets"].metadata["versions"]:
        raise SourcePinUnavailable(
            URBAN_HEAT_DATASETS["heat_assets"], "an asset was updated since"
        )
    ids: dict[str, list[str]] = {}
    for layer in composites.values():
        ids |= layer.meta["scene_ids_by_collection"]
    for part, name in (("lcz", "lcz"), ("age_structure", "worldpop")):
        wanted = list(sources[part].metadata["ids"])
        require_held(
            URBAN_HEAT_DATASETS[part],
            wanted,
            heat_ee.collection_ids(name, g),  # type: ignore[arg-type]
        )
        ids[name] = wanted
    with tempfile.TemporaryDirectory() as tmp:
        return heat_inputs.ee_inputs(
            g,
            ids,
            points,
            region_m,
            Path(tmp),
            window=(p.window or ("", ""))[:2],
            scale_m=float(p.legacy_scale_m or 0.0),
        )


def gather(
    ctx: LoaderContext,
    p: UrbanHeatLoaderParams,
    sources: dict[str, ResolvedSource],
    points: dict[str, Points],
    region_m: Any,
    composites: dict[str, LayerFile],
    details: dict[str, Any],
) -> Inputs:
    """Heat's own inputs on legacy's grids, by the run's method, from its pins."""
    if p.method == "legacy_ee":
        return _earth_engine(p, sources, points, region_m, composites)
    return _open(ctx, p, sources, points, region_m, details)


def legacy_run(
    ctx: LoaderContext,
    p: UrbanHeatLoaderParams,
    upstreams: dict[str, Any],
    sources: dict[str, ResolvedSource],
    details: dict[str, Any],
) -> LegacyRun:
    """Legacy's inputs gathered and its arithmetic run, on legacy's grids. ``details``
    gains what the run read, its ranges and quintiles, and why it is not checked
    against legacy when it is not."""
    from ghsci.imagery import legacy_grid, legacy_heat_inputs
    from ghsci.imagery.ee_emulation import simplified
    from ghsci.imagery.legacy_heat_index import ADAPTIVE, index, input_range
    from ghsci.loaders.builtins import _upstreams

    if p.metric_crs is None or p.legacy_scale_m is None or p.window is None:
        raise ValueError("UrbanHeatLoader: resolve_runtime_params must run first")
    region, buffered = _legacy_study.regions(p, owner=_OWNER)
    region_m, buffer_m = _legacy_study.in_metric(p.metric_crs, region, buffered)
    points = legacy_grid.grids(region_m, buffer_m, p.metric_crs, p.legacy_scale_m)
    composites = _composites(p, upstreams, points)
    raster = _upstreams.grid_raster(
        upstreams["raster_grid"], owner="urban_heat under a legacy method"
    )
    satellite = {
        key: grids
        for role in _COMPOSITES
        for key, grids in composites[role].grids().items()
    }
    layers = {
        "lst": satellite["lst"],
        "lsa": satellite["albedo"],
        "ndvi": satellite["ndvi"],
        "ndbi": satellite["ndbi"],
        "popd": legacy_heat_inputs.density(
            str(raster.source_path),
            points,
            nodata_is_nobody=raster.nodata_policy == "zero",
            band=raster.band,
        ),
    }
    inputs = gather(ctx, p, sources, points, region_m, composites, details)
    layers |= inputs.layers
    # legacy:1892 ranges density on its raster's own 1 km pixels: here, on the squares
    cells = points["cells"]
    popd_range = input_range(
        layers["popd"]["cells"],
        shapely.contains_xy(
            region_m.intersection(simplified(region_m)), cells.x, cells.y
        ),
    )
    ranges = {**(inputs.ranges or {}), "popd": popd_range}
    found = index(
        layers,
        points,
        region_m,
        buffer_m,
        inputs.land,
        ranges=ranges,
        region_shares=inputs.region_shares,
    )
    details |= {
        "method": p.method,
        "metric_crs": p.metric_crs,
        "scale_m": p.legacy_scale_m,
        "hot_season": list(p.window),
        "inputs": inputs.details,
        "scene_ids": {
            role: layer.meta["scene_ids_by_collection"]
            for role, layer in composites.items()
        },
        "ranges": {
            key: None if scored_on is None else list(scored_on)
            for key, scored_on in sorted(found.ranges.items())
        },
        "quintiles": None if found.quintiles is None else list(found.quintiles),
        "not_checked_against_legacy": legacy_grid.unmeasured(
            region,
            region_m.area / 1e6,
            int(p.window[0][:4]),
            p.buffer_m,
        ),
    }
    missing = [key for key in ADAPTIVE if key not in layers]
    if missing:
        details["no_index"] = _NO_INDEX.format(missing=", ".join(missing))
    return LegacyRun(
        metric_crs=p.metric_crs,
        grids=points,
        region_m=region_m,
        buffer_m=buffer_m,
        layers=layers,
        land=inputs.land,
        index=found,
    )


def derive(
    ctx: LoaderContext,
    p: UrbanHeatLoaderParams,
    upstreams: dict[str, Any],
    sources: dict[str, ResolvedSource],
    details: dict[str, Any],
) -> dict[str, tuple[str, np.ndarray]]:
    """Per observation key, its unit and its value on each project cell (in the
    raster grid's order): ``legacy_run``, then each project cell takes the
    coverage-weighted mean of the legacy cells it touches, and for the class and the
    climate zone the one covering most of it."""
    from ghsci.imagery import legacy_grid
    from ghsci.imagery.zonal import squares_to_cells
    from ghsci.loaders.builtins import _upstreams

    run = legacy_run(ctx, p, upstreams, sources, details)
    geometries = [
        _upstreams.decode_wkb_hex(f.geometry_wkb_hex)
        for f in _upstreams.grid_cells(upstreams["raster_grid"])
    ]
    units = INPUT_COLUMNS | {
        key: (name, _RESULT_UNITS.get(key, "score_0_100"))
        for key, name in LEGACY_RESULT_KEYS.items()
    }
    on_cells = run.index.cells | {"land": run.index.cells["land"] / 100.0}
    grid = legacy_grid.grid_of(run.grids["cells"])
    columns: dict[str, tuple[str, np.ndarray]] = {}
    for op, keys in (
        ("mean", [k for k in units if k in on_cells and k not in _BY_MAJORITY]),
        ("mode", [k for k in _BY_MAJORITY if k in on_cells]),
    ):
        if not keys:
            continue
        stats = squares_to_cells(
            np.stack([on_cells[key] for key in keys]), grid, geometries, op=op
        )
        for column, key in enumerate(keys):
            name, unit = units[key]
            columns[name] = (unit, stats[:, column])
    return columns


__all__ = [
    "INPUT_COLUMNS",
    "LEGACY_RESULT_KEYS",
    "LegacyRun",
    "derive",
    "gather",
    "legacy_run",
]
