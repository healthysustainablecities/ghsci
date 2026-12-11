"""The hot-season composites under heat's legacy methods (``legacy_open``, ``legacy_ee``).

``hot_season``'s loaders delegate here when ``method`` is not ``reviewed``. The season is
``heat_season``'s (an optional upstream, required under these methods), never CHELSA's.
The scenes are legacy's: Landsat 8 alone, Level-2 temperature and top-of-atmosphere
albedo (from USGS with an account, else surface reflectance), and Sentinel-2 under 90 %
cloud with the QA60 mask. The layer is written on legacy's two grids, ``cells.tif`` and
``lattice.tif``, each band with its mask (``ghsci.imagery.legacy_grid.write_grids``).

- ``legacy_open``: Planetary Computer's Landsat 8 and Earth Search's Sentinel-2, read
  as Earth Engine reads them (``ghsci.imagery.legacy_heat``); the Landsat 8 scenes
  Planetary Computer lacks are read from USGS when the account is set, else named.
- ``legacy_ee``: legacy's expressions on Earth Engine (``ghsci.imagery.heat_ee``).

The pin is the window and the scene ids per collection; a rerun checks they are still
served and reuses the file, keyed by the method, sensor, CRS, scale, window, scenes and
albedo source.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from ghsci._hashing import canonical_digest, tagged_digest
from ghsci.loaders.builtins import _legacy_study, _upstreams
from ghsci.loaders.pins import require_held
from ghsci.loaders.types import CuratedWriteBatch, LoaderContext, ResolvedSource

if TYPE_CHECKING:
    from ghsci.imagery.heat_ee import Sensor, SensorLayer

#: Moves every legacy composite when the open route's reading changes.
OPEN_RECIPE_VERSION = "legacy-2"
_EARTH_ENGINE = "earthengine.googleapis.com"
#: ``hot_season``'s sensor → ``heat_ee``'s layer and its value bands.
_LAYER: dict[str, SensorLayer] = {"landsat": "landsat", "sentinel2": "sentinel2"}


def runtime(
    cls: Any, params: dict[str, Any], upstreams: dict[str, Any]
) -> dict[str, Any]:
    """The acquisition bounds, ``heat_season``'s window and scale, and the albedo
    source. No climate is read."""
    from ghsci.settings.deployment import DeploymentConfig

    p = cls.PARAMS.model_validate(params)
    season = _legacy_study.season_params(
        upstreams, method=p.method, metric_crs=p.metric_crs, owner=cls.TYPE
    )
    region, acquisition, _ = _legacy_study.study(
        upstreams,
        region_ref=p.region_record_ref,
        buffered_ref=p.acquisition_region_record_ref,
        owner=cls.__name__,
    )
    albedo = None
    if cls.SENSOR == "landsat":
        account = DeploymentConfig().usgs.credentials()
        albedo = "toa" if p.method == "legacy_ee" or account is not None else "sr"
    return (
        params
        | season
        | {
            "acquisition_bounds": acquisition.bounds,
            "region_wkt": region.wkt,
            "buffered_wkt": acquisition.wkt,
            "albedo_source": albedo,
        }
    )


def selector(cls: Any, p: Any) -> str:
    """What chooses the scenes: a pin stands only while it is unchanged."""
    if p.acquisition_bounds is None or p.window is None:
        raise ValueError(f"{cls.__name__}: resolve_runtime_params must run first")
    return tagged_digest(
        "hot_season_source_legacy_v1",
        cls.TYPE,
        p.method,
        _EARTH_ENGINE if p.method == "legacy_ee" else cls._catalogue(p),
        p.model_dump(include={"collection", "max_scene_cloud_pct"}),
        p.year,
        list(p.window),
        p.metric_crs,
        p.legacy_scale_m,
        p.albedo_source,
        [float(b) for b in p.acquisition_bounds],
    )


def _geometries(p: Any) -> Any:
    from ghsci.imagery import heat_ee

    return heat_ee.geometries(*_legacy_study.regions(p, owner="hot_season"))


def _held(cls: Any, p: Any, ids: dict[str, list[str]]) -> None:
    """``SourcePinUnavailable`` if a pinned scene is no longer served."""
    from ghsci.imagery import heat_ee

    if p.method == "legacy_ee":
        g = _geometries(p)
        for sensor, wanted in ids.items():
            require_held(
                cls.DATASET,
                wanted,
                heat_ee.held(cast("Sensor", sensor), tuple(p.window), g, wanted),
            )
        return
    cls._items(p, ids[cls.SENSOR])


def _usgs(p: Any, metadata: dict[str, Any]) -> dict[str, list[str]]:
    """The USGS scenes the albedo reads, when it reads them (an account is set): part
    of the pin and of the file, so a scene USGS adds or withdraws moves both."""
    if p.albedo_source != "toa" or "usgs_listed_ids" not in metadata:
        return {}
    return {
        "usgs_listed": list(metadata["usgs_listed_ids"]),
        "usgs_missing_from_planetary": list(metadata["missing_from_planetary"]),
    }


def source(cls: Any, p: Any, pin: ResolvedSource | None) -> ResolvedSource:
    """The pinned scenes, checked to be still served; with no pin, the season's."""
    from ghsci.imagery import heat_ee, landsat

    start, end = p.window
    if pin is not None:
        _held(cls, p, pin.metadata["scene_ids"])
        return pin
    metadata: dict[str, Any] = {"season": {"start": start, "end": end}}
    if p.method == "legacy_ee":
        g = _geometries(p)
        ids = {
            sensor: heat_ee.scene_ids(sensor, (start, end), g)
            for sensor in heat_ee.SENSORS[_LAYER[cls.SENSOR]]
        }
    else:
        found = cls._search(p, start, end)
        if cls.SENSOR == "landsat":
            found = [i for i in found if i["properties"].get("platform") == "landsat-8"]
            listed = landsat.listed_by_usgs(p.acquisition_bounds, start, end)
            metadata["missing_from_planetary"] = landsat.missing_from_planetary(
                p.acquisition_bounds, start, end, found, listed=listed
            )
            metadata["usgs_listed_ids"] = [str(i["id"]) for i in listed]
        ids = {cls.SENSOR: [str(i["id"]) for i in found]}
    usgs = _usgs(p, metadata)
    metadata |= {"scene_ids": ids, "albedo_source": p.albedo_source}
    return ResolvedSource(
        source_key=selector(cls, p),
        provider="earth_engine" if p.method == "legacy_ee" else "stac",
        source_uri=_EARTH_ENGINE if p.method == "legacy_ee" else cls._catalogue(p),
        identity_sha256=tagged_digest(
            "hot_season_legacy_scenes", [start, end], ids | usgs
        ),
        resolved_at=datetime.now(UTC),
        metadata=metadata,
    )


def _open_layers(
    cls: Any, p: Any, src: ResolvedSource, grids: dict[str, Any], blocks: Any
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The open route's season on legacy's grids."""
    from ghsci.imagery import landsat, legacy_heat, usgs
    from ghsci.settings.deployment import DeploymentConfig

    items = cls._items(p, src.metadata["scene_ids"][cls.SENSOR])
    if cls.SENSOR == "sentinel2":
        return legacy_heat.sentinel2_season(items, grids, blocks=blocks)
    if p.albedo_source == "sr":
        layers, found = legacy_heat.landsat_season(items, grids, blocks=blocks)
        return layers, found | {
            "not_read_without_usgs": src.metadata["missing_from_planetary"]
        }
    account = DeploymentConfig().usgs.credentials()
    if account is None:
        raise ValueError(
            f"{cls.TYPE}: the pin reads albedo from USGS, and no USGS account is set "
            "(GHSCI_USGS__USERNAME, GHSCI_USGS__M2M_TOKEN)"
        )
    start, end = p.window
    wanted = list(src.metadata["usgs_listed_ids"])
    listed = [
        i
        for i in landsat.listed_by_usgs(p.acquisition_bounds, start, end)
        if str(i["id"]) in wanted
    ]
    require_held(cls.DATASET, wanted, (str(i["id"]) for i in listed))
    session = usgs.Session(*account)
    from_usgs, toa = usgs.season_scenes(
        session,
        listed,
        p.acquisition_bounds,
        start,
        end,
        missing=src.metadata["missing_from_planetary"],
    )
    return legacy_heat.landsat_season(
        items + from_usgs, grids, blocks=blocks, toa_items=toa, resolve=session.resolve
    )


def derive(
    cls: Any, ctx: LoaderContext, p: Any, upstreams: dict[str, Any], src: ResolvedSource
) -> CuratedWriteBatch:
    """The layer on legacy's two grids, built once per pin."""
    from ghsci.imagery import heat_ee, layers, legacy_grid
    from ghsci.imagery.read import block_store

    points = legacy_grid.grids(
        *_legacy_study.in_metric(
            p.metric_crs, *_legacy_study.regions(p, owner=cls.__name__)
        ),
        p.metric_crs,
        p.legacy_scale_m,
    )
    grids = {name: legacy_grid.grid_of(pts) for name, pts in points.items()}
    ids: dict[str, list[str]] = src.metadata["scene_ids"]
    scene_ids = sorted(i for sensor in ids.values() for i in sensor)
    earth_engine = p.method == "legacy_ee"
    key = canonical_digest(
        {
            "recipe": heat_ee.RECIPE_VERSION if earth_engine else OPEN_RECIPE_VERSION,
            "method": p.method,
            "sensor": cls.SENSOR,
            "metric_crs": p.metric_crs,
            "scale_m": p.legacy_scale_m,
            "window": list(p.window),
            "scenes": ids | _usgs(p, src.metadata),
            "albedo_source": p.albedo_source,
            # legacy's grids follow the region and its buffer
            "grid": {name: dict(g.__dict__) for name, g in grids.items()},
        }
    )
    bands = legacy_grid.band_names(heat_ee.BANDS[_LAYER[cls.SENSOR]])

    def build(staging: Path) -> dict[str, Any]:
        if earth_engine:
            g = _geometries(p)
            heat_ee.build(_LAYER[cls.SENSOR], tuple(p.window), g, ids, grids, staging)
            return {}
        with block_store(ctx) as blocks:
            season, found = _open_layers(cls, p, src, points, blocks)
        legacy_grid.write_grids(season, points, staging)
        return {"found": found}

    cached = layers.build_layer(
        ctx,
        namespace=cls.TYPE,
        key=key,
        tifs=("cells.tif", "lattice.tif"),
        bands=bands,
        grid={name: dict(g.__dict__) for name, g in grids.items()},
        scene_ids=scene_ids,
        build=build,
        artifact_kind=f"{cls.SENSOR}_hot_season_legacy",
        producer=f"ghsci.loaders.{cls.TYPE}",
        producer_version=heat_ee.RECIPE_VERSION
        if earth_engine
        else OPEN_RECIPE_VERSION,
        input_manifest={"scenes": ids, "window": list(p.window)},
    )
    acquisition = _upstreams.region_polygon(
        upstreams["region"], p.acquisition_region_record_ref, loader_name=cls.__name__
    )
    return layers.layer_batch(
        ctx,
        feature_type_id=p.feature_type_id,
        type_slug=cls.TYPE,
        geometry=acquisition,
        cached=cached,
        tifs=("cells.tif", "lattice.tif"),
        run={
            "period": list(p.window),
            "method": p.method,
            "scenes_found": len(scene_ids),
            # the index pins Earth Engine's ranges on these same images
            "scene_ids_by_collection": ids,
        },
        details={
            "outcome": "ok",
            "method": p.method,
            "hot_season": list(p.window),
            "composite_cache": cached.outcome,
        },
    )
