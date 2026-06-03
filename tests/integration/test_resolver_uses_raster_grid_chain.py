"""M10.6.4 task #124 — orchestrator-level parity for the new
RasterGridLoader population chain.

Per Codex finding #1: the previous Las Palmas e2e parity probe
called RasterGridLoader.derive() directly, bypassing the
orchestration resolver. Without this test, the production apply
path (which goes through ``resolve_apply_args``) could continue
using the old [RegionLoader, GridLoader, GhsPopLoader] chain
silently and the parity probe would still pass.

This test asserts:

1. ``resolve_apply_args`` returns ``loader_classes == [RegionLoader,
   RasterGridLoader]`` exactly. No GridLoader, no GhsPopLoader.
2. ``sources`` keys are exactly ``{"region", "raster_grid"}`` —
   no ``"grid_cells"`` slot, no ``"population"`` slot in the new
   chain.
3. ``params_by_role["raster_grid"]`` carries the population
   ``source_path`` and the registered ``feature_type_id`` for
   ``grid_cell``.
4. End-to-end ``LoaderRunner.run`` against a synthetic raster
   produces region + grid_cell features + population observations
   on a real backend.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from ghsci.indicators import indicator_registry
from ghsci.loaders import LoaderRunner, loader_registry
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.orchestration import resolve_apply_args, validate_static_apply_config
from ghsci.settings import (
    CountryReference,
    CRSReference,
    ProjectConfig,
    ProjectSources,
    RegionFromBounds,
    SourceSelection,
)
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId


@pytest.fixture
def project_backend(
    tmp_path: Path,
) -> Iterator[tuple[Any, Any, ProjectId, ConfigSnapshotId]]:
    """Memory backend for fast resolver-shape assertions."""
    from ghsci.storage.memory import MemoryBackend

    project_id = ProjectId(uuid4())
    snapshot_id = ConfigSnapshotId(uuid4())
    backend = MemoryBackend()
    pb = backend.open_project_backend(project_id)
    pb.indicator_catalog.sync(indicator_registry.to_manifest())
    yield backend, pb, project_id, snapshot_id


def _make_synthetic_cog(path: Path) -> None:
    """Tiny GeoTIFF whose bounds intersect the (0, 0, 0.5, 0.5) bbox
    used in the test config. Synthetic — passes rio_cogeo.cog_validate
    on default-strict because the image is small and well-formed."""
    transform = from_origin(0.0, 0.5, 0.05, 0.05)  # ~5.5km pixels at equator
    profile = {
        "driver": "GTiff",
        "height": 10,
        "width": 10,
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:4326",
        "transform": transform,
    }
    pixels = (np.arange(100, dtype="float32") + 1.0).reshape(10, 10)
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(pixels, 1)


def _project_config(raster_path: Path) -> ProjectConfig:
    return ProjectConfig(
        name="test-las-palmas-via-resolver",
        codename="test",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",  # legacy slot name; resolver maps it
                preset="ghs_pop_2023a",
                params={
                    "source_path": str(raster_path),
                    "attribute_key": "population_total",
                    "unit": "people",
                    "validate_as_cog": False,  # synthetic raster; skip COG check
                },
            ),
        ),
    )


@pytest.mark.integration
def test_resolved_chain_is_exactly_region_then_raster_grid(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """Codex finding #1: the resolver must return the new chain
    [RegionLoader, RasterGridLoader] — no GridLoader, no GhsPopLoader.

    Catches the regression where someone migrates RasterGridLoader
    in but forgets to remove the legacy chain from the resolver.
    """
    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = _project_config(raster)

    args = resolve_apply_args(cfg, pb)

    assert args.loader_classes == [RegionLoader, RasterGridLoader], (
        f"resolver returned {[c.__name__ for c in args.loader_classes]}; "
        "expected [RegionLoader, RasterGridLoader] — Codex M10.6.4 finding #1"
    )


@pytest.mark.integration
def test_resolved_sources_keys_are_region_and_raster_grid(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """The ``sources`` mapping must use the new integration_role
    keys: ``region`` and ``raster_grid``. No ``grid_cells``, no
    ``population`` slot in the new chain."""
    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = _project_config(raster)

    args = resolve_apply_args(cfg, pb)

    assert set(args.sources.keys()) == {
        "region",
        "raster_grid",
    }, f'sources keys {set(args.sources.keys())!r} != {{"region", "raster_grid"}}'
    assert set(args.params_by_role.keys()) == {"region", "raster_grid"}, (
        f"params_by_role keys {set(args.params_by_role.keys())!r} != "
        '{"region", "raster_grid"}'
    )


@pytest.mark.integration
def test_resolved_raster_grid_params_carry_source_path(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """The raster_grid params must include source_path (from the
    project config's population source) and feature_type_id (from
    the registered grid_cell feature type)."""
    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = _project_config(raster)

    args = resolve_apply_args(cfg, pb)
    rg_params = args.params_by_role["raster_grid"]

    assert rg_params["source_path"] == str(raster)
    assert "feature_type_id" in rg_params
    # Must NOT carry the legacy GridLoader knob.
    assert "cell_size_deg" not in rg_params


@pytest.mark.integration
def test_full_apply_via_resolver_writes_population_observations(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """End-to-end: resolve → run loader chain via LoaderRunner →
    verify region feature + grid_cell features + per-pixel
    population observations land on the backend.

    This is the production-path validation Codex specifically
    asked for — the prior parity probe bypassed the resolver."""
    _backend, pb, project_id, snapshot_id = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = _project_config(raster)

    args = resolve_apply_args(cfg, pb)
    runner = LoaderRunner(
        project_backend=pb,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        orchestrator_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )
    runner.run(
        args.loader_classes,
        sources=args.sources,
        params_by_role=args.params_by_role,
    )

    # Region feature exists.
    region_feats = pb.feature.list_current_features(feature_type_slug="region")
    assert len(region_feats) == 1

    # Grid cells exist (one per raster pixel inside region; raster
    # is 10×10 = 100 pixels, all inside the (0,0)→(0.5,0.5) bbox).
    grid_feats = pb.feature.list_current_features(feature_type_slug="grid_cell")
    assert len(grid_feats) > 0, "RasterGridLoader emitted no grid_cell features"

    # Population observations exist (one per grid cell) under the
    # configured attribute_key.
    obs = pb.observation.list_current_observations(
        attribute_key="population_total",
        feature_type_slug="grid_cell",
    )
    assert len(obs) > 0, (
        "RasterGridLoader did not emit population_total observations "
        "through the orchestrator-resolved chain"
    )
    # Sanity: roughly one obs per cell.
    assert len(obs) >= len(grid_feats) // 2


# ---- Codex round-2 finding #1: indicator scheduling --------------


@pytest.mark.integration
def test_resolved_indicator_slugs_includes_population_per_sqkm(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """The resolver MUST schedule ``population_per_sqkm`` when the
    population slot is configured — even though RasterGridLoader's
    static spec carries no ``produces_observation_keys``. The
    planner derives the produced key from the resolved
    ``attribute_key`` param.

    Codex M10.6.4 round-2 finding #1: without this, applies could
    succeed with zero indicator results despite loaders writing
    correct observations (silent feature loss).
    """
    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = _project_config(raster)

    args = resolve_apply_args(cfg, pb)

    assert "population_per_sqkm" in args.indicator_slugs, (
        f"resolver returned indicator_slugs={args.indicator_slugs!r}; "
        "expected population_per_sqkm to be schedulable when the "
        "population slot is configured. RasterGridLoader.attribute_key "
        "should drive the planner's produced-keys set."
    )


# ---- Codex round-2 finding #2: population defaults ---------------


@pytest.mark.integration
def test_population_defaults_applied_when_user_omits(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """A config that supplies only source_path under
    sources.population.params must still get the canonical
    population observation contract (attribute_key='population_total',
    unit='people'). Otherwise existing GhsPopLoader-shaped configs
    silently switch to RasterGridLoader's general defaults
    ('raster_value'/'raster_unit') and break downstream indicators.

    Codex M10.6.4 round-2 finding #2.
    """
    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    # Minimal config: source_path only, NO attribute_key/unit.
    cfg = ProjectConfig(
        name="test-pop-defaults",
        codename="test",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={
                    "source_path": str(raster),
                    "validate_as_cog": False,
                },
            ),
        ),
    )

    args = resolve_apply_args(cfg, pb)
    rg_params = args.params_by_role["raster_grid"]

    assert rg_params["attribute_key"] == "population_total", (
        f"resolver default for population slot is attribute_key="
        f"{rg_params.get('attribute_key')!r}, expected 'population_total'"
    )
    assert rg_params["unit"] == "people"


@pytest.mark.integration
def test_population_user_override_still_wins(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """The defaults must NOT clobber explicit operator overrides.
    A config that sets attribute_key='custom_key' keeps it."""
    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = ProjectConfig(
        name="test-pop-override",
        codename="test",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={
                    "source_path": str(raster),
                    "attribute_key": "custom_key",
                    "unit": "custom_unit",
                    "validate_as_cog": False,
                },
            ),
        ),
    )
    args = resolve_apply_args(cfg, pb)
    rg_params = args.params_by_role["raster_grid"]
    assert rg_params["attribute_key"] == "custom_key"
    assert rg_params["unit"] == "custom_unit"


# ---- File-based region plumbing ---------------------------------


@pytest.mark.integration
def test_resolver_passes_through_file_based_region(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """When ``ProjectConfig.region`` is ``RegionFromFile``, the resolver
    passes ``kind='file'`` + a file spec into RegionLoader's
    params (instead of the bounds shape)."""
    import geopandas as gpd
    from shapely.geometry import box

    from ghsci.settings.region import RegionFromFile

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)

    region_path = tmp_path / "region.gpkg"
    gpd.GeoDataFrame(
        {"name": ["alpha"]}, geometry=[box(0.0, 0.0, 0.5, 0.5)], crs="EPSG:4326"
    ).to_file(region_path, driver="GPKG")

    cfg = ProjectConfig(
        name="test-region-file",
        codename="test",
        region=RegionFromFile(path=region_path, where='name == "alpha"'),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={
                    "source_path": str(raster),
                    "validate_as_cog": False,
                },
            ),
        ),
    )
    args = resolve_apply_args(cfg, pb)
    rp = args.params_by_role["region"]
    assert rp["kind"] == "file"
    assert rp["file"]["path"] == str(region_path)
    assert rp["file"]["where"] == 'name == "alpha"'
    assert "bbox" not in rp
    # No explicit source CRS and no project default: keep the conservative
    # EPSG:4326 fallback. metric_crs is an operation CRS, not a file source CRS.
    assert rp["file"]["source_crs"] == "EPSG:4326"
    assert rp["file"]["source_crs"] != "EPSG:32633"


@pytest.mark.integration
def test_resolver_region_file_strips_provenance_fields(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """``RegionFromFile`` provenance fields (``original_filename`` / ``size_bytes``)
    are UI/lineage only — the resolver must NOT forward them into the RegionLoader
    file spec, whose ``FileSpec`` is ``extra="forbid"``. Without the exclusion, an
    uploaded-file region would raise on apply."""
    import geopandas as gpd
    from shapely.geometry import box

    from ghsci.settings.region import RegionFromFile

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    region_path = tmp_path / "region.gpkg"
    gpd.GeoDataFrame(
        {"name": ["alpha"]}, geometry=[box(0.0, 0.0, 0.5, 0.5)], crs="EPSG:4326"
    ).to_file(region_path, driver="GPKG")

    cfg = _project_config(raster).model_copy(
        update={
            "region": RegionFromFile(
                path=region_path,
                original_filename="cork_boundary.gpkg",
                size_bytes=2_415_919,
            ),
        }
    )
    # Must not raise (FileSpec would reject the extra keys), and the file spec
    # carries only the geometry-relevant fields.
    rp = resolve_apply_args(cfg, pb).params_by_role["region"]
    assert rp["file"]["path"] == str(region_path)
    assert "original_filename" not in rp["file"]
    assert "size_bytes" not in rp["file"]


@pytest.mark.integration
def test_resolver_region_file_source_crs_precedence(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    import geopandas as gpd
    from shapely.geometry import box

    from ghsci.settings.region import RegionFromFile

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    region_path = tmp_path / "region.gpkg"
    gpd.GeoDataFrame(
        {"name": ["alpha"]}, geometry=[box(0.0, 0.0, 0.5, 0.5)], crs="EPSG:4326"
    ).to_file(region_path, driver="GPKG")

    base = _project_config(raster)
    cfg = base.model_copy(
        update={
            "region": RegionFromFile(path=region_path, source_crs="EPSG:3857"),
            "default_source_crs": CRSReference(id="EPSG:25830"),
            "metric_crs": CRSReference(id="EPSG:32633"),
        }
    )
    rp = resolve_apply_args(cfg, pb).params_by_role["region"]
    assert rp["file"]["source_crs"] == "EPSG:3857"

    cfg = base.model_copy(
        update={
            "region": RegionFromFile(path=region_path),
            "default_source_crs": CRSReference(id="EPSG:25830"),
            "metric_crs": CRSReference(id="EPSG:32633"),
        }
    )
    rp = resolve_apply_args(cfg, pb).params_by_role["region"]
    assert rp["file"]["source_crs"] == "EPSG:25830"
    assert rp["file"]["source_crs"] != "EPSG:32633"


@pytest.mark.integration
def test_resolver_uses_canonical_staged_region_file_params(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    import geopandas as gpd
    from shapely.geometry import box

    from ghsci.settings.region import RegionFromFile

    _backend, pb, _pid, _snap = project_backend
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    raster = uploads / "ras.tif"
    region_path = uploads / "region.gpkg"
    _make_synthetic_cog(raster)
    gpd.GeoDataFrame(
        {"name": ["alpha"]}, geometry=[box(0.0, 0.0, 0.5, 0.5)], crs="EPSG:4326"
    ).to_file(region_path, driver="GPKG")

    cfg = _project_config(raster).model_copy(
        update={"region": RegionFromFile(path=region_path)}
    )
    canonical = validate_static_apply_config(
        cfg, uploads_dir=uploads, staging_dir=staging
    )
    args = resolve_apply_args(
        cfg,
        pb,
        uploads_dir=uploads,
        staging_dir=staging,
        canonical_pop_params=canonical.canonical_pop_params,
        canonical_osm_params=canonical.canonical_osm_params,
        canonical_region_params=canonical.canonical_region_params,
    )

    rp = args.params_by_role["region"]
    assert rp["file"]["path"] != str(region_path)
    assert Path(rp["file"]["path"]).is_relative_to(staging)


@pytest.mark.integration
@pytest.mark.parametrize("expected_kind", ["wkt", "geojson"])
def test_resolver_passes_through_inline_region_sources(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId],
    tmp_path: Path,
    expected_kind: str,
) -> None:
    from ghsci.settings.region import RegionFromGeoJSON, RegionFromWKT

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    if expected_kind == "wkt":
        region = RegionFromWKT(wkt="POLYGON((0 0,1 0,1 1,0 1,0 0))")
        expected_key = "wkt"
    else:
        region = RegionFromGeoJSON(
            geojson={
                "type": "Polygon",
                "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
            }
        )
        expected_key = "geojson"

    cfg = ProjectConfig(
        name=f"test-region-{expected_kind}",
        codename="test",
        region=region,
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={
                    "source_path": str(raster),
                    "validate_as_cog": False,
                },
            ),
        ),
    )
    args = resolve_apply_args(cfg, pb)
    rp = args.params_by_role["region"]
    assert rp["kind"] == expected_kind
    assert expected_key in rp
    assert "bbox" not in rp


@pytest.mark.integration
def test_resolver_passes_through_pinned_place_region_source(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId],
    tmp_path: Path,
) -> None:
    from ghsci.settings.region import RegionFromPlace

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = ProjectConfig(
        name="test-region-place",
        codename="test",
        region=RegionFromPlace(
            query="Las Palmas",
            country_code="ES",
            osm_type="relation",
            osm_id=123,
        ),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={"source_path": str(raster), "validate_as_cog": False},
            ),
        ),
    )
    rp = resolve_apply_args(cfg, pb).params_by_role["region"]
    assert rp["kind"] == "place"
    assert rp["place"]["osm_type"] == "relation"
    assert rp["place"]["osm_id"] == 123
    assert "bbox" not in rp


# ---- M10.7.1: OSM + Network chain extension ----------------------


@pytest.mark.integration
def test_resolver_extends_chain_when_osm_source_configured(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """When ProjectSources.osm is set, the resolver appends OsmLoader
    + NetworkLoader to the loader chain and registers the matching
    source rows. Without OSM configured, the chain stays at
    [RegionLoader, RasterGridLoader] (population-only)."""
    from ghsci.settings import DatasetMetadata

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake-pbf-bytes")

    cfg = ProjectConfig(
        name="osm-extension-test",
        codename="osm-test",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={"source_path": str(raster), "validate_as_cog": False},
            ),
            osm=SourceSelection(
                loader="osm_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="OSM PBF (test)",
                    attribution="© OpenStreetMap contributors",
                    license="ODbL",
                    citations=["OpenStreetMap"],
                ),
                params={"source_path": str(pbf)},
            ),
        ),
    )
    args = resolve_apply_args(cfg, pb)
    chain = [c.__name__ for c in args.loader_classes]
    # Chain extends with OSM + Network (M10.7.1) AND
    # SamplePoint + POI + OpenSpace + Accessibility (M10.7.2).
    assert chain == [
        "RegionLoader",
        "RasterGridLoader",
        "OsmLoader",
        "NetworkLoader",
        "SamplePointLoader",
        "PoiLoader",
        "OpenSpaceLoader",
        "AccessibilityLoader",
    ], f"chain mismatch: {chain}"

    # Sources dict carries every new slot; params_by_role too.
    for slot in (
        "osm",
        "network",
        "sample_points",
        "poi",
        "open_space",
        "accessibility",
    ):
        assert slot in args.sources, f"sources missing {slot!r}"
        assert slot in args.params_by_role, f"params_by_role missing {slot!r}"
    assert args.params_by_role["osm"]["source_path"] == str(pbf)
    assert "feature_type_id" in args.params_by_role["network"]
    # Accessibility params force EPSG:4326 for v1 (every upstream
    # loader writes 4326). M10.7.5 enables density emission
    # unconditionally — target_year + grid_cells_crs + pop_attribute_key
    # are wired so AccessibilityLoader emits population + intersection
    # density observations alongside Family-1 distances.
    acc_params = args.params_by_role["accessibility"]
    assert acc_params["poi_crs"] == "EPSG:4326"
    assert acc_params["target_year"] == 2024
    assert acc_params["grid_cells_crs"] == "EPSG:4326"
    assert acc_params["pop_attribute_key"] == "population_total"


@pytest.mark.integration
def test_resolver_chain_stays_short_when_osm_omitted(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """The OSM extension is opt-in. A config that omits sources.osm
    keeps the chain at [RegionLoader, RasterGridLoader] — preserves
    backward-compatible behaviour for population-only applies."""
    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)

    cfg = _project_config(raster)  # the existing helper, no osm
    args = resolve_apply_args(cfg, pb)
    chain = [c.__name__ for c in args.loader_classes]
    assert chain == ["RegionLoader", "RasterGridLoader"]
    assert "osm" not in args.sources
    assert "network" not in args.sources


@pytest.mark.integration
def test_resolver_wires_gtfs_when_feed_configured(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """M10.7.3: when one or more GTFS feeds are configured under
    ``sources.gtfs``, the resolver inserts GtfsLoader ahead of
    AccessibilityLoader in the chain, registers a ``gtfs`` source
    row, and forwards feed_paths + representative_date into the
    loader params. The chain length grows from 8 (M10.7.2) to 9."""
    from ghsci.settings import DatasetMetadata

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake-pbf-bytes")
    gtfs_zip = tmp_path / "feed.zip"
    gtfs_zip.write_bytes(b"fake-gtfs-zip")

    cfg = ProjectConfig(
        name="gtfs-extension-test",
        codename="gtfs-test",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={"source_path": str(raster), "validate_as_cog": False},
            ),
            osm=SourceSelection(
                loader="osm_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="OSM PBF (test)",
                    attribution="© OpenStreetMap contributors",
                    license="ODbL",
                    citations=["OpenStreetMap"],
                ),
                params={"source_path": str(pbf)},
            ),
            gtfs=[
                SourceSelection(
                    loader="gtfs_loader",
                    preset=None,
                    metadata=DatasetMetadata(
                        title="Test GTFS feed",
                        attribution="Test agency",
                        license="CC-BY-4.0",
                        citations=["Test agency 2024"],
                    ),
                    params={
                        "source_path": str(gtfs_zip),
                        "representative_date": "20240515",
                        "threshold_class": "frequent_30",
                    },
                ),
            ],
        ),
    )
    args = resolve_apply_args(cfg, pb)
    chain = [c.__name__ for c in args.loader_classes]
    assert chain == [
        "RegionLoader",
        "RasterGridLoader",
        "OsmLoader",
        "NetworkLoader",
        "SamplePointLoader",
        "PoiLoader",
        "OpenSpaceLoader",
        "GtfsLoader",
        "AccessibilityLoader",
    ], f"chain mismatch: {chain}"
    assert "gtfs" in args.sources
    gtfs_params = args.params_by_role["gtfs"]
    assert gtfs_params["feed_paths"] == [str(gtfs_zip)]
    assert gtfs_params["representative_date"] == "20240515"
    assert gtfs_params["threshold_class"] == "frequent_30"
    assert "feature_type_id" in gtfs_params


@pytest.mark.integration
def test_resolver_rejects_gtfs_entry_missing_source_path(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """A GTFS source entry without ``source_path`` in params is a
    config error — the resolver raises UnresolvableConfigError
    rather than silently registering a loader with an empty
    feed_paths list (GtfsLoaderParams would reject that, but the
    failure mode is clearer if surfaced here)."""
    from ghsci.orchestration.resolver import UnresolvableConfigError
    from ghsci.settings import DatasetMetadata

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake")

    cfg = ProjectConfig(
        name="gtfs-bad",
        codename="gtfs-bad",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={"source_path": str(raster), "validate_as_cog": False},
            ),
            osm=SourceSelection(
                loader="osm_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="OSM PBF (test)",
                    attribution="© OpenStreetMap contributors",
                    license="ODbL",
                    citations=["OpenStreetMap"],
                ),
                params={"source_path": str(pbf)},
            ),
            gtfs=[
                SourceSelection(
                    loader="gtfs_loader",
                    preset=None,
                    metadata=DatasetMetadata(
                        title="Bad GTFS",
                        attribution="x",
                        license="CC-BY-4.0",
                        citations=["x"],
                    ),
                    params={"representative_date": "20240515"},  # no source_path
                ),
            ],
        ),
    )
    with pytest.raises(UnresolvableConfigError, match="source_path"):
        resolve_apply_args(cfg, pb)


@pytest.mark.integration
def test_resolver_skips_gtfs_when_osm_omitted(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """GTFS wiring is nested inside the OSM block — without OSM the
    accessibility chain isn't wired, so GtfsLoader has no consumer.
    The resolver leaves GTFS unwired in that case rather than
    running it for no benefit."""
    from ghsci.settings import DatasetMetadata

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    gtfs_zip = tmp_path / "feed.zip"
    gtfs_zip.write_bytes(b"fake")

    cfg = _project_config(raster)
    # Inject a GTFS entry post-hoc — bypass the ProjectSources
    # validation by reconstructing.
    cfg = cfg.model_copy(
        update={
            "sources": cfg.sources.model_copy(
                update={
                    "gtfs": [
                        SourceSelection(
                            loader="gtfs_loader",
                            preset=None,
                            metadata=DatasetMetadata(
                                title="Orphan GTFS",
                                attribution="x",
                                license="CC-BY-4.0",
                                citations=["x"],
                            ),
                            params={
                                "source_path": str(gtfs_zip),
                                "representative_date": "20240515",
                            },
                        ),
                    ],
                }
            )
        }
    )
    args = resolve_apply_args(cfg, pb)
    chain = [c.__name__ for c in args.loader_classes]
    assert "GtfsLoader" not in chain
    assert "gtfs" not in args.sources


@pytest.mark.integration
def test_family_3_composites_scheduled_when_osm_chain_wired(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """M10.7.4: Family 3 composites (sp_daily_living_score,
    sp_walkability_index, local_walkability) auto-schedule when the
    full accessibility chain runs. They have indicator-to-indicator
    dependencies, not loader-keyed dependencies, so the planner only
    needs the upstream Family-1/2 indicators to be schedulable —
    which they are once AccessibilityLoader is wired.

    Note: sp_walkability_index and local_walkability ALSO depend on
    sp_local_nh_avg_pop_density (Family 2), which needs density
    observations emitted by AccessibilityLoader (target_year +
    grid_cells_crs gate). The resolver does not enable density yet
    (M10.7.5 coordinates that with RasterGridLoader's year-suffix
    convention). Those slugs schedule but won't produce real rows
    until density emission ships."""
    from ghsci.settings import DatasetMetadata

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake")

    cfg = ProjectConfig(
        name="family3-test",
        codename="fam3",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={"source_path": str(raster), "validate_as_cog": False},
            ),
            osm=SourceSelection(
                loader="osm_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="OSM",
                    attribution="OSM contributors",
                    license="ODbL",
                    citations=["OSM"],
                ),
                params={"source_path": str(pbf)},
            ),
        ),
    )
    args = resolve_apply_args(cfg, pb)
    scheduled = set(args.indicator_slugs)
    # Family 3 composites — all three should appear in the planner's
    # schedulable set when the full chain is wired.
    expected_family_3 = {
        "sp_daily_living_score",
        "sp_walkability_index",
        "local_walkability",
        # Legacy variants ship alongside the modern slugs.
        "sp_daily_living_score__legacy",
        "sp_walkability_index__legacy",
        "local_walkability__legacy",
    }
    missing = expected_family_3 - scheduled
    assert not missing, f"Family 3 composites missing from planner: {missing}"


@pytest.mark.integration
def test_resolver_propagates_raster_grid_attribute_key_to_accessibility(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """M10.7.5: when the operator overrides RasterGridLoader's
    ``attribute_key`` via population params, the resolver passes the
    same key to AccessibilityLoader's ``pop_attribute_key``. Without
    this, density would silently scan a key the chain never wrote
    when the operator picks a custom attribute_key."""
    from ghsci.settings import DatasetMetadata

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake")

    cfg = ProjectConfig(
        name="custom-attr-key",
        codename="custom",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={
                    "source_path": str(raster),
                    "validate_as_cog": False,
                    # Operator override.
                    "attribute_key": "my_custom_pop_key",
                },
            ),
            osm=SourceSelection(
                loader="osm_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="OSM",
                    attribution="OSM contributors",
                    license="ODbL",
                    citations=["OSM"],
                ),
                params={"source_path": str(pbf)},
            ),
        ),
    )
    args = resolve_apply_args(cfg, pb)
    assert args.params_by_role["raster_grid"]["attribute_key"] == "my_custom_pop_key"
    assert (
        args.params_by_role["accessibility"]["pop_attribute_key"] == "my_custom_pop_key"
    )


@pytest.mark.integration
def test_accessibility_feature_types_skipped_when_osm_omitted(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """M10.7 review I2: feature types only the accessibility chain
    needs (sample_point, poi, open_space, pt_stop) are not upserted
    on population-only projects. Catalog browsers + audit tooling
    can rely on feature_type presence to mean "this project has
    features of that type" rather than "this project went through
    the resolver"."""
    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)

    cfg = _project_config(raster)  # population-only, no OSM
    resolve_apply_args(cfg, pb)

    registered = {ft.type_slug for ft in pb.feature_type.list()}
    assert "grid_cell" in registered
    assert "region" in registered
    # Accessibility-chain types must NOT be registered yet.
    for slug in ("sample_point", "poi", "open_space", "pt_stop"):
        assert slug not in registered, (
            f"feature type {slug!r} was registered for a pop-only project — "
            "M10.7 review I2 regression"
        )


@pytest.mark.integration
def test_accessibility_feature_types_registered_when_osm_configured(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """Companion to the above: when OSM IS configured, every
    accessibility-chain feature type lands in the catalog. Together
    they pin the conditional-registration contract."""
    from ghsci.settings import DatasetMetadata

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake")

    cfg = ProjectConfig(
        name="osm-ftype-test",
        codename="osm-ft",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={"source_path": str(raster), "validate_as_cog": False},
            ),
            osm=SourceSelection(
                loader="osm_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="OSM",
                    attribution="OSM contributors",
                    license="ODbL",
                    citations=["OSM"],
                ),
                params={"source_path": str(pbf)},
            ),
        ),
    )
    resolve_apply_args(cfg, pb)
    registered = {ft.type_slug for ft in pb.feature_type.list()}
    for slug in ("sample_point", "poi", "open_space", "pt_stop"):
        assert slug in registered, f"expected feature_type {slug!r} registered"


@pytest.mark.integration
def test_gtfs_rejects_divergent_representative_date_across_feeds(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """M10.7 review C2: when multiple GTFS feeds carry different
    representative_date values, the resolver must raise rather than
    silently using the first entry's date. Silently dropping per-feed
    dates produces subtly wrong headway statistics for multi-operator
    cities (Hong Kong, London) — exactly the failure mode the
    'fail loud rather than silently' architecture posture targets."""
    from ghsci.orchestration.resolver import UnresolvableConfigError
    from ghsci.settings import DatasetMetadata

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake")
    feed_a = tmp_path / "a.zip"
    feed_b = tmp_path / "b.zip"
    feed_a.write_bytes(b"feed_a")
    feed_b.write_bytes(b"feed_b")

    def _gtfs_entry(path: Path, date: str) -> SourceSelection:
        from ghsci.settings import DatasetMetadata as _DM

        return SourceSelection(
            loader="gtfs_loader",
            preset=None,
            metadata=_DM(
                title=f"feed-{path.stem}",
                attribution="x",
                license="CC-BY-4.0",
                citations=["x"],
            ),
            params={"source_path": str(path), "representative_date": date},
        )

    cfg = ProjectConfig(
        name="multi-gtfs",
        codename="multi-gtfs",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={"source_path": str(raster), "validate_as_cog": False},
            ),
            osm=SourceSelection(
                loader="osm_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="OSM",
                    attribution="OSM contributors",
                    license="ODbL",
                    citations=["OSM"],
                ),
                params={"source_path": str(pbf)},
            ),
            gtfs=[
                _gtfs_entry(feed_a, "20240515"),
                _gtfs_entry(feed_b, "20240601"),  # divergent
            ],
        ),
    )
    with pytest.raises(UnresolvableConfigError, match="representative_date"):
        resolve_apply_args(cfg, pb)


@pytest.mark.integration
def test_antimeridian_bbox_rejected_at_config_construction() -> None:
    """Round-2 portability: bbox with west > east (antimeridian
    crossing) is rejected at ProjectConfig construction by
    RegionFromBounds's Pydantic validator — no resolver-level guard
    needed. Pin the validator behaviour so a future loosening
    surfaces here rather than silently producing degenerate rasterio
    windows downstream."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="lon_min < lon_max"):
        # Suva, Fiji-ish — crosses 180°.
        RegionFromBounds(bbox=(177.0, -19.0, -179.5, -17.5))


@pytest.mark.integration
def test_gtfs_rejects_entry_with_omitted_representative_date(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """Round-2 C2: a non-first GTFS entry that omits the
    representative_date key must raise — silently inheriting the
    first entry's date was ambiguous and could mask operator
    mistakes."""
    from ghsci.orchestration.resolver import UnresolvableConfigError
    from ghsci.settings import DatasetMetadata

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"x")
    feed_a = tmp_path / "a.zip"
    feed_b = tmp_path / "b.zip"
    feed_a.write_bytes(b"a")
    feed_b.write_bytes(b"b")

    cfg = ProjectConfig(
        name="omitted-date",
        codename="omit",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={"source_path": str(raster), "validate_as_cog": False},
            ),
            osm=SourceSelection(
                loader="osm_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="OSM",
                    attribution="OSM contributors",
                    license="ODbL",
                    citations=["OSM"],
                ),
                params={"source_path": str(pbf)},
            ),
            gtfs=[
                SourceSelection(
                    loader="gtfs_loader",
                    preset=None,
                    metadata=DatasetMetadata(
                        title="A",
                        attribution="x",
                        license="CC-BY-4.0",
                        citations=["x"],
                    ),
                    params={
                        "source_path": str(feed_a),
                        "representative_date": "20240515",
                    },
                ),
                SourceSelection(
                    loader="gtfs_loader",
                    preset=None,
                    metadata=DatasetMetadata(
                        title="B",
                        attribution="x",
                        license="CC-BY-4.0",
                        citations=["x"],
                    ),
                    # Entry #2 omits representative_date — must raise.
                    params={"source_path": str(feed_b)},
                ),
            ],
        ),
    )
    with pytest.raises(UnresolvableConfigError, match="representative_date"):
        resolve_apply_args(cfg, pb)


@pytest.mark.unit
def test_gtfs_loader_source_fingerprint_rejects_symlink(tmp_path: Path) -> None:
    """Round-2 I1: GtfsLoader.source_fingerprint refuses to follow
    a symlink. A symlink in feed_paths could be swapped to point at
    a different file mid-life and the fingerprint over the target's
    bytes would silently shift lineage."""
    from ghsci.loaders.builtins.gtfs import GtfsLoader

    real = tmp_path / "real.zip"
    real.write_bytes(b"some gtfs bytes")
    link = tmp_path / "link.zip"
    link.symlink_to(real)

    with pytest.raises(ValueError, match="symlink"):
        GtfsLoader.source_fingerprint({"feed_paths": [str(link)]})


@pytest.mark.unit
def test_gtfs_loader_source_fingerprint_changes_when_bytes_change(
    tmp_path: Path,
) -> None:
    """Idempotency contract: the fingerprint must change when any
    feed's bytes change. Pins the SHA-256-over-bytes guarantee."""
    from ghsci.loaders.builtins.gtfs import GtfsLoader

    feed = tmp_path / "feed.zip"
    feed.write_bytes(b"v1 bytes")
    fp_v1 = GtfsLoader.source_fingerprint({"feed_paths": [str(feed)]})
    feed.write_bytes(b"v2 bytes - same path, different content")
    fp_v2 = GtfsLoader.source_fingerprint({"feed_paths": [str(feed)]})
    assert fp_v1 != fp_v2


@pytest.mark.integration
def test_network_feature_type_not_registered_for_pop_only_project(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """Round-2 I2 extension: network feature type was leaking
    unconditionally into population-only projects. It should only
    register when the OSM chain is wired (same posture as
    sample_point/poi/open_space/pt_stop)."""
    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = _project_config(raster)
    resolve_apply_args(cfg, pb)
    registered = {ft.type_slug for ft in pb.feature_type.list()}
    assert "network" not in registered, (
        "network feature_type leaked into pop-only project — round-2 I2 regression"
    )


@pytest.mark.integration
def test_gtfs_rejects_divergent_threshold_class_across_feeds(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """Round-4 GTFS optional-knob divergence: apply-window knobs
    (time_window, threshold_class, route_types, agency_ids,
    interpolate_stop_times, legacy_no_direction_split) must match
    across entries. v1 runs ONE GtfsLoader invocation across every
    feed; entry #1 setting threshold_class='frequent_30' while entry
    #2 sets 'frequent_20' was silently dropping entry #2's value.
    Now it raises."""
    from ghsci.orchestration.resolver import UnresolvableConfigError
    from ghsci.settings import DatasetMetadata

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"x")
    feed_a = tmp_path / "a.zip"
    feed_b = tmp_path / "b.zip"
    feed_a.write_bytes(b"a")
    feed_b.write_bytes(b"b")

    def _gtfs(path: Path, threshold: str) -> SourceSelection:
        from ghsci.settings import DatasetMetadata as _DM

        return SourceSelection(
            loader="gtfs_loader",
            preset=None,
            metadata=_DM(
                title=f"feed-{path.stem}",
                attribution="x",
                license="CC-BY-4.0",
                citations=["x"],
            ),
            params={
                "source_path": str(path),
                "representative_date": "20240515",
                "threshold_class": threshold,
            },
        )

    cfg = ProjectConfig(
        name="multi-threshold",
        codename="multi-threshold",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={"source_path": str(raster), "validate_as_cog": False},
            ),
            osm=SourceSelection(
                loader="osm_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="OSM",
                    attribution="OSM contributors",
                    license="ODbL",
                    citations=["OSM"],
                ),
                params={"source_path": str(pbf)},
            ),
            gtfs=[
                _gtfs(feed_a, "frequent_30"),
                _gtfs(feed_b, "frequent_20"),  # divergent
            ],
        ),
    )
    with pytest.raises(UnresolvableConfigError, match="threshold_class"):
        resolve_apply_args(cfg, pb)


# ---- Region buffer (edge-effect mitigation) ----------------------


def _osm_buffer_config(
    raster: Path, pbf: Path, *, region_buffer_m: float, gtfs: Path | None = None
) -> Any:
    from ghsci.settings import DatasetMetadata

    gtfs_sources = (
        [
            SourceSelection(
                loader="gtfs_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="GTFS",
                    attribution="agency",
                    license="CC-BY-4.0",
                    citations=["agency"],
                ),
                params={
                    "source_path": str(gtfs),
                    "representative_date": "20240515",
                },
            )
        ]
        if gtfs is not None
        else []
    )
    return ProjectConfig(
        name="buffer-test",
        codename="buffer",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        region_buffer_m=region_buffer_m,
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={"source_path": str(raster), "validate_as_cog": False},
            ),
            osm=SourceSelection(
                loader="osm_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="OSM",
                    attribution="OSM contributors",
                    license="ODbL",
                    citations=["OSM"],
                ),
                params={"source_path": str(pbf)},
            ),
            gtfs=gtfs_sources,
        ),
    )


@pytest.mark.integration
def test_buffer_points_acquisition_loaders_at_buffered_region(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """With ``region_buffer_m > 0``: the region params carry the buffer (in
    ``metric_crs``), the acquisition loaders (network / sample_points / poi /
    open_space) read ``project_region_buffered``, and the analysis grid
    (raster_grid) stays on the unbuffered ``project_region``."""
    from ghsci.loaders.builtins.region import (
        REGION_BUFFERED_SOURCE_RECORD_REF,
        REGION_SOURCE_RECORD_REF,
    )

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake")
    gtfs = tmp_path / "feed.zip"
    gtfs.write_bytes(b"fake-gtfs")

    args = resolve_apply_args(
        _osm_buffer_config(raster, pbf, region_buffer_m=1600.0, gtfs=gtfs), pb
    )

    region_params = args.params_by_role["region"]
    assert region_params["region_buffer_m"] == 1600.0
    assert region_params["buffer_crs"] == "EPSG:32633"

    # Every acquisition loader that clips to the region polygon — including GTFS
    # (transit stops) — reads the buffered region.
    for slot in ("network", "sample_points", "poi", "open_space", "gtfs"):
        assert (
            args.params_by_role[slot]["region_record_ref"]
            == REGION_BUFFERED_SOURCE_RECORD_REF
        ), f"{slot} should read the buffered region"

    # RasterGridLoader has no region_record_ref override → defaults to the
    # unbuffered analysis region.
    assert (
        args.params_by_role["raster_grid"].get(
            "region_record_ref", REGION_SOURCE_RECORD_REF
        )
        == REGION_SOURCE_RECORD_REF
    )

    # The OSM fetch AOI is widened to the buffered bbox so the PBF covers the
    # buffered network.
    aoi = args.params_by_role["osm"]["aoi_bbox"]
    assert aoi[0] < 0.0 and aoi[1] < 0.0 and aoi[2] > 0.5 and aoi[3] > 0.5


@pytest.mark.integration
def test_no_buffer_keeps_acquisition_loaders_on_analysis_region(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """Default (``region_buffer_m=0``): no buffer params on the region, and the
    acquisition loaders read the unbuffered analysis region — preserving the
    pre-buffer behaviour exactly."""
    from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake")

    args = resolve_apply_args(_osm_buffer_config(raster, pbf, region_buffer_m=0.0), pb)

    region_params = args.params_by_role["region"]
    assert "region_buffer_m" not in region_params
    assert "buffer_crs" not in region_params

    for slot in ("network", "sample_points", "poi", "open_space"):
        assert (
            args.params_by_role[slot]["region_record_ref"] == REGION_SOURCE_RECORD_REF
        )
    assert args.params_by_role["osm"].get("aoi_bbox") is None
