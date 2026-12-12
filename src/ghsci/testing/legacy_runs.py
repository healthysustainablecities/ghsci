"""Legacy's heat layers of a reference city through the app's own runner, for the gates
(``tests/integration/test_heat_layers_live.py``) and the notebooks.

``run_layers`` keeps one project per city and method under ``folder`` (its id is
stable, its database reopened), so a second call is an app rerun: every loader whose
inputs are unchanged is reused. It runs the region, ``heat_season`` and the two
hot-season composites under heat's legacy method; population is not read (slice 3).
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import numpy as np
import pandas as pd

from ghsci.testing import legacy_reference

if TYPE_CHECKING:
    from ghsci.loaders.builtins._urban_heat_legacy import LegacyRun
    from ghsci.loaders.result import LoaderRunResult

#: Legacy's buffer around the region, in metres.
BUFFER_M = 1600.0
#: The population preset the project names (not read by the layers).
POPULATION = "ghsl_ghs_pop_r2023a"
#: Our band → legacy's table key (``legacy_reference.TABLES``).
_TABLES = {"lst": "lst", "albedo": "lsa", "ndvi": "ndvi", "ndbi": "ndbi"}
_LAYERS = {"lst": "landsat_hot_season", "albedo": "landsat_hot_season"} | {
    "ndvi": "s2_hot_season",
    "ndbi": "s2_hot_season",
}


@dataclass(frozen=True)
class Place:
    """Where a run goes: a name (it keys the run's project), the region in EPSG:4326,
    the CRS legacy's cells are in, and the year whose season is read."""

    name: str
    region: Any
    metric_crs: str
    year: int


def place(city: str) -> Place:
    """A reference city as a ``Place``: its region, CRS and season's year."""
    reference = legacy_reference.reference_cities()[city]
    return Place(
        name=city,
        region=legacy_reference.reference_region(city),
        metric_crs=reference.crs,
        year=int(reference.hot_season[0][:4]),
    )


@dataclass(frozen=True)
class LayerRun:
    results: dict[str, LoaderRunResult]
    #: Wall time per loader, in run order.
    seconds: dict[str, float]
    #: Whether the runner reused the loader's previous run in this folder.
    reused: dict[str, bool]
    #: The project the run is kept under in its folder.
    project_id: str = ""
    #: The downloads the run kept (its ``cache_dir``), which ``legacy_cells`` reads.
    cache_dir: Path | None = None


def window(run: LayerRun) -> tuple[str, str]:
    """The season ``heat_season`` found."""
    from ghsci.loaders.builtins._layer_roles import window_of

    return window_of(run.results["heat_season"])


def run_layers(
    city: str,
    method: Literal["legacy_open", "legacy_ee"],
    folder: Path,
    *,
    cache_dir: Path | None = None,
) -> LayerRun:
    """The region, legacy's season and its two composites of ``city`` under
    ``method``, on the project ``folder`` keeps for them."""
    return _run(city, method, folder, cache_dir=cache_dir, index=False)


def run_heat(
    target: str | Place,
    method: Literal["legacy_open", "legacy_ee"],
    folder: Path,
    *,
    cache_dir: Path | None = None,
    population_path: Path | None = None,
) -> LayerRun:
    """``run_layers``, then population on the grid and legacy's index (``urban_heat``
    under ``method``). ``target`` is a reference city's code or any ``Place``;
    ``population_path`` replaces the GHS-POP preset with a raster of one's own."""
    return _run(
        target,
        method,
        folder,
        cache_dir=cache_dir,
        index=True,
        population_path=population_path,
    )


def _run(
    target: str | Place,
    method: Literal["legacy_open", "legacy_ee"],
    folder: Path,
    *,
    cache_dir: Path | None,
    index: bool,
    population_path: Path | None = None,
) -> LayerRun:
    from ghsci.indicators import indicator_registry
    from ghsci.loaders import LoaderRunner, loader_registry
    from ghsci.loaders.builtins.heat_season import HeatSeasonLoader
    from ghsci.loaders.builtins.hot_season import (
        LandsatHotSeasonLoader,
        S2HotSeasonLoader,
    )
    from ghsci.loaders.builtins.raster_grid import RasterGridLoader
    from ghsci.loaders.builtins.region import RegionLoader
    from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader
    from ghsci.orchestration import resolve_apply_args
    from ghsci.settings import DatasetMetadata, SourceSelection
    from ghsci.settings.deployment import DeploymentConfig
    from ghsci.settings.project_config import CRSReference
    from ghsci.settings.region import RegionFromWKT
    from ghsci.storage.duckdb import DuckdbBackend
    from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
    from ghsci.storage.sqlite.backend import SqliteControlPlane
    from ghsci.testing import make_osm_source, make_project_config

    where = place(target) if isinstance(target, str) else target
    folder.mkdir(parents=True, exist_ok=True)
    catalog = folder / "sources.sqlite"
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(folder),
                "global_db_path": str(folder / "global.duckdb"),
                "project_db_dir": str(folder / "projects"),
            }
        }
    )
    backend = DuckdbBackend(deployment)
    try:
        pid = ProjectId(uuid5(NAMESPACE_URL, f"ghsci-legacy/{where.name}/{method}"))
        pb = backend.open_project_backend(pid)
        pb.indicator_catalog.sync(indicator_registry.to_manifest())
        config = make_project_config(
            name=f"legacy-{where.name}",
            codename=f"legacy-{where.name}",
            region=RegionFromWKT(wkt=where.region.wkt),
            buffer_m=BUFFER_M,
            population=(
                SourceSelection(
                    loader="raster_grid_loader", preset=POPULATION, params={}
                )
                if population_path is None
                else SourceSelection(
                    loader="raster_grid_loader",
                    preset=None,
                    metadata=DatasetMetadata(
                        title="population",
                        attribution="own raster",
                        license="unknown",
                        citations=["a population raster of ones own"],
                    ),
                    params={
                        "source_path": str(population_path),
                        "value_semantics": "count",
                        "nodata_policy": "zero",
                        "dataset_id": "custom:"
                        + hashlib.sha256(population_path.read_bytes()).hexdigest(),
                    },
                )
            ),
            osm=make_osm_source(),
            metric_crs=CRSReference(id=where.metric_crs),
        )
        # the control-plane row the source pins refer to: the app's apply writes it
        plane = SqliteControlPlane(catalog)
        try:
            plane.project_config.save_intent(pid, config)
        finally:
            plane.close()
        cache = cache_dir or folder / "cache"
        args = resolve_apply_args(
            config,
            pb,
            population_cache_dir=cache / "population",
            climate_cache_dir=cache / "climate",
            cache_catalog_path=catalog,
            cache_enabled=True,
        )
        season_type = pb.feature_type.upsert_feature_type(
            type_slug="heat_season", name="Heat season", geometry_family="polygon"
        )
        sources = dict(args.sources)
        sources["heat_season"] = pb.source_catalog.register_or_get_source(
            slot_name="heat_season",
            provider="derived",
            storage_type="raster",
            integration_role="custom",
            loader="heat_season",
            upstream_version=None,
            citation={
                "title": "MODIS MOD11A1 v6.1",
                "attribution": "NASA LP DAAC",
                "license": "public domain",
            },
        ).id
        legacy = {"method": method, "metric_crs": where.metric_crs}
        params = dict(args.params_by_role)
        params["heat_season"] = legacy | {
            "feature_type_id": str(season_type.id),
            "year": where.year,
            "fetch_cache_dir": str(cache / "modis"),
            "fetch_cache_catalog_path": str(catalog),
            "fetch_cache_enabled": True,
        }
        for role in ("landsat_hot_season", "s2_hot_season", "urban_heat"):
            params[role] = params[role] | legacy
        runner = LoaderRunner(
            project_backend=pb,
            project_id=pid,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            phase_run_id=RunId(uuid4()),
            scratch_dir=folder / "scratch",
            artifact_dir=folder / "artifacts",
            cache_dir=cache,
            cache_catalog_path=catalog,
            registry=loader_registry,
        )
        results: dict[str, LoaderRunResult] = {}
        seconds: dict[str, float] = {}
        chain: list[type] = [
            RegionLoader,
            HeatSeasonLoader,
            LandsatHotSeasonLoader,
            S2HotSeasonLoader,
        ]
        if index:
            chain += [RasterGridLoader, UrbanHeatLoader]
        for cls in chain:
            started = time.perf_counter()
            results = runner.run_one(
                cls, results=results, sources=sources, params_by_role=params
            )
            role = next(r for r in results if r not in seconds)
            seconds[role] = time.perf_counter() - started
    finally:
        backend.close()
    return LayerRun(
        results=results,
        seconds=seconds,
        reused=_reused(folder, results),
        project_id=str(pid),
        cache_dir=cache,
    )


def _reused(folder: Path, results: dict[str, LoaderRunResult]) -> dict[str, bool]:
    """Whether each loader's ingestion run is the one the previous call kept."""
    kept = folder / "runs.json"
    before = json.loads(kept.read_text()) if kept.exists() else {}
    now = {role: str(r.ingestion_run_id) for role, r in results.items()}
    kept.write_text(json.dumps(now))
    return {role: before.get(role) == run for role, run in now.items()}


def layer_values(run: LayerRun, city: str) -> pd.DataFrame:
    """Ours and legacy's ``lst``, ``albedo``, ``ndvi`` and ``ndbi`` on legacy's cells
    (those of its index, every cell touching the region), a row each; a value one side
    lacks is NaN there. Our layers also cover the buffer, which legacy keeps no row of."""
    import rasterio

    from ghsci.imagery.layers import Layer

    out = legacy_reference.legacy_cells(city, "guhvi_guhvi", {})[["key"]]
    for name, role in _LAYERS.items():
        layer = Layer.from_upstream(run.results[role], role)
        bands = list(layer.meta["bands"])
        with rasterio.open(layer.file("cells")) as src:
            value = src.read(bands.index(name) + 1).astype(np.float64)
            mask = src.read(bands.index(f"{name}_mask") + 1)
            rows, cols = np.indices(value.shape)
            x, y = rasterio.transform.xy(src.transform, rows.ravel(), cols.ravel())
        ours = pd.DataFrame(
            {
                "key": legacy_reference.cell_keys(x, y),
                f"{name}_ours": np.where(mask > 0, value, np.nan).ravel(),
            }
        )
        table, column = legacy_reference.TABLES[_TABLES[name]]
        legacy = legacy_reference.legacy_cells(city, table, {column: f"{name}_legacy"})
        out = out.merge(legacy[["key", f"{name}_legacy"]], on="key", how="left")
        out = out.merge(ours, on="key", how="left")
    return out


def legacy_cells(run: LayerRun, folder: Path) -> LegacyRun:
    """Legacy's inputs and index on its own grids, for ``run``'s ``urban_heat``: the
    loader's arithmetic again on the inputs its pins name, nothing written."""
    from datetime import UTC, datetime

    from ghsci.cache.sources import source_catalog_for
    from ghsci.loaders.builtins import _urban_heat_legacy
    from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader, UrbanHeatLoaderParams
    from ghsci.loaders.pins import pinned_sources_for
    from ghsci.loaders.types import LoaderContext
    from ghsci.storage.ids import ConfigSnapshotId, DataSourceId, ProjectId

    result = run.results["urban_heat"]
    catalog = folder / "sources.sqlite"
    sources = pinned_sources_for(
        catalog=source_catalog_for(str(catalog.resolve())),
        project_id=run.project_id,
        loader_role="urban_heat",
        selectors=UrbanHeatLoader.source_selector(result.params),
        mode="use_available",
    )
    scratch = folder / "scratch" / "legacy_cells"
    ctx = LoaderContext(
        project_id=ProjectId(UUID(run.project_id)),
        source_id=DataSourceId(uuid4()),
        ingestion_run_id=result.ingestion_run_id,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        raw_dir=scratch / "raw",
        standardized_dir=scratch / "standardized",
        work_dir=scratch / "work",
        cache_dir=run.cache_dir or folder / "cache",
        cache_catalog_path=catalog,
        resolved_sources=sources,
        params=dict(result.params),
        started_at=datetime.now(UTC),
    )
    return _urban_heat_legacy.legacy_run(
        ctx,
        UrbanHeatLoaderParams.model_validate(result.params),
        run.results,
        sources,
        {},
    )


def index_outcomes(run: LayerRun, folder: Path, city: str) -> dict[str, Any]:
    """The study's comparison of ``run``'s index with legacy's run of ``city``."""
    legacy = legacy_cells(run, folder)
    return legacy_reference.compare_heat(city, legacy.grids["cells"], legacy.index)


__all__ = [
    "BUFFER_M",
    "POPULATION",
    "LayerRun",
    "Place",
    "index_outcomes",
    "layer_values",
    "legacy_cells",
    "place",
    "run_heat",
    "run_layers",
    "window",
]
