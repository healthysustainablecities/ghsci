"""The real minimal apply chain, driven directly through the Orchestrator.

For integration tests that need *genuine* loader/indicator data-path behavior —
ingestion-run idempotency on changed bytes/params, feature-id stability, real
indicator results for the compare endpoint — WITHOUT the full OSM chain that a
real ``/apply`` now resolves (OSM is mandatory). It runs the legacy population
chain ``[RegionLoader, RasterGridLoader]`` (+ ``population_per_sqkm`` and the two
results it divides, :data:`POPULATION_DENSITY_SLUGS`) on a tiny raster, by passing the loader classes to ``Orchestrator`` explicitly (the
resolver is bypassed, so OSM is never wired).

Consolidates the pattern from ``tests/integration/test_orchestrator.py`` so the
restored tests reuse it instead of re-deriving it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ghsci.indicators import indicator_registry
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.orchestration import Orchestrator
from tests._support.control_plane import seed_project
from tests._support.progress import plane_progress

#: ``population_per_sqkm`` and the two stored results it is the ratio of
#: (``city_profile.RATIOS``): the density cannot run without them.
POPULATION_DENSITY_SLUGS = ["grid_population", "grid_area_sqkm", "population_per_sqkm"]

_CITATION = {
    "title": "test",
    "attribution": "test",
    "license": "CC0-1.0",
    "citations": ["test"],
}


def write_population_raster(
    path: Path,
    *,
    base: float = 1.0,
    shape: tuple[int, int] = (2, 2),
    origin: tuple[float, float] = (0.0, 0.2),
    pixel: float = 0.1,
    crs: str = "EPSG:4326",
) -> Path:
    """A tiny GeoTIFF population raster (default 2×2 → 4 grid cells covering
    bbox (0,0)→(0.2,0.2)). ``base`` shifts the pixel values so callers can write
    byte-distinct rasters to exercise source-fingerprint idempotency."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    height, width = shape
    transform = from_origin(origin[0], origin[1], pixel, pixel)
    profile = {
        "driver": "GTiff",
        "height": height,
        "width": width,
        "count": 1,
        "dtype": "float32",
        "crs": crs,
        "transform": transform,
    }
    pixels = (np.arange(height * width, dtype="float32") + base).reshape(height, width)
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(pixels, 1)
    return path


def seed_real_chain_backend(project_backend: Any) -> dict[str, Any]:
    """Register the region + grid_cell feature types and region + population
    source rows the real chain writes against, and sync the indicator catalog
    (so ``population_per_sqkm`` can run). Idempotent."""
    region_ft = project_backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    grid_ft = project_backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    )
    region_src = project_backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="custom",
        storage_type="vector",
        integration_role="region",
        loader="region",
        upstream_version="v1",
        preset_id=None,
        citation=_CITATION,
    )
    raster_grid_src = project_backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid",
        upstream_version="v1",
        preset_id=None,
        citation=_CITATION,
    )
    project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
    return {
        "region_ftype": region_ft.id,
        "grid_ftype": grid_ft.id,
        "region_src": region_src.id,
        "raster_grid_src": raster_grid_src.id,
    }


def build_real_orchestrator(
    *,
    global_backend: Any,
    project_backend: Any,
    project_id: Any,
    config_snapshot_id: Any,
    seeded: dict[str, Any],
    raster_path: Path,
    scratch_dir: Path,
    bbox: tuple[float, float, float, float] = (0.0, 0.0, 0.2, 0.2),
    attribute_key: str = "population_total",
    with_indicator: bool = True,
    code_version: str = "test",
    raster_grid_params: dict[str, Any] | None = None,
    **extra: Any,
) -> Orchestrator:
    """An ``Orchestrator`` wired to the real ``[RegionLoader, RasterGridLoader]``
    chain (+ :data:`POPULATION_DENSITY_SLUGS` unless ``with_indicator=False``). Pass
    different ``raster_path``/``bbox``/``attribute_key`` across runs to exercise
    idempotency. ``**extra`` forwards extra Orchestrator kwargs (e.g.
    ``event_bus``, ``lineage_emitter``, ``created_by``). ``raster_grid_params``
    is merged over the loader's params (e.g. to select the canonical grid)."""
    return Orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=config_snapshot_id,
        scratch_dir=scratch_dir,
        code_version=code_version,
        loader_classes=[RegionLoader, RasterGridLoader],
        indicator_slugs=list(POPULATION_DENSITY_SLUGS) if with_indicator else [],
        sources={
            "region": seeded["region_src"],
            "raster_grid": seeded["raster_grid_src"],
        },
        params_by_role={
            "region": {
                "bounds": {"bbox": tuple(bbox)},
                "feature_type_id": str(seeded["region_ftype"]),
                # buffer off → a single (analysis) region. This minimal-chain seam
                # exercises plumbing, not the buffered acquisition region that
                # RegionLoader also emits when buffer_m > 0.
                "buffer_m": 0.0,
            },
            "raster_grid": {
                "feature_type_id": str(seeded["grid_ftype"]),
                "source_path": str(raster_path),
                "attribute_key": attribute_key,
                "unit": "people",
                "validate_as_cog": False,
                **(raster_grid_params or {}),
            },
        },
        **extra,
    )


def run_real_apply(
    *,
    global_backend: Any,
    plane: Any,
    project_id: Any,
    tmp_path: Path,
    bbox: tuple[float, float, float, float] = (0.0, 0.0, 0.2, 0.2),
    raster_path: Path | None = None,
    base: float = 1.0,
    scratch_name: str = "scratch",
    with_indicator: bool = True,
) -> tuple[Any, Any, dict[str, Any]]:
    """Full real apply: seed_project + create_snapshot a valid config, seed the
    project backend, then build+run the real chain through the Orchestrator,
    whose progress lands on a fresh phase run in ``plane``.

    Returns ``(snapshot, final_run, seeded)``. Use this to populate a backend
    with real grid cells + indicator results (e.g. before exercising the compare
    endpoint over the same ``global_backend``)."""
    from ghsci.settings import RegionFromBounds
    from ghsci.testing import make_population_source, make_project_config

    if raster_path is None:
        raster_path = write_population_raster(tmp_path / "pop.tif", base=base)

    cfg = make_project_config(
        region=RegionFromBounds(bbox=tuple(bbox)),
        population=make_population_source(
            params={"source_path": str(raster_path), "validate_as_cog": False}
        ),
    )
    seed_project(plane.project_config, project_id, cfg)
    snap = plane.project_config.create_snapshot(
        project_id, cfg, source="api", code_version="test"
    )
    project_backend = global_backend.open_project_backend(project_id)
    seeded = seed_real_chain_backend(project_backend)
    orch = build_real_orchestrator(
        global_backend=plane_progress(plane, project_id),
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        seeded=seeded,
        raster_path=raster_path,
        scratch_dir=tmp_path / scratch_name,
        bbox=bbox,
        with_indicator=with_indicator,
    )
    final = orch.run()
    return snap, final, seeded
