"""M10.6.4 task #124 — orchestrator-level parity for the new
RasterGridLoader population chain.

Per Codex finding #1: the previous Las Palmas e2e parity probe
called RasterGridLoader.derive() directly, bypassing the
orchestration resolver. Without this test, the production apply
path (which goes through ``resolve_apply_args``) could continue
using a legacy population chain (not [RegionLoader, RasterGridLoader])
silently and the parity probe would still pass.

This test asserts:

1. ``resolve_apply_args`` returns ``loader_classes == [RegionLoader,
   RasterGridLoader]`` exactly. No legacy loaders.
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
    CRSReference,
    DatasetMetadata,
    ProjectConfig,
    RegionFromBounds,
    SourceSelection,
)
from ghsci.settings.aggregation import LegacyGridAggregation, NativeGridAggregation
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from ghsci.testing import (
    make_osm_source,
    make_population_source,
    make_project_config,
)
from tests._support.duckdb_backend import duckdb_backend


@pytest.fixture
def project_backend(
    tmp_path: Path,
) -> Iterator[tuple[Any, Any, ProjectId, ConfigSnapshotId]]:
    """Real ephemeral DuckDB backend for resolver-shape assertions."""
    project_id = ProjectId(uuid4())
    snapshot_id = ConfigSnapshotId(uuid4())
    with duckdb_backend(tmp_path) as backend:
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


# The full mandatory loader chain a default (OSM, no GTFS) project resolves to.
# The accessibility computation is no longer a loader (it runs as scalar
# ``direct`` indicators in the compute run), so it is absent from the ingest
# chain; SamplePoint/Poi/OpenSpace stay (they produce the curated features the
# accessibility indicators consume).
FULL_CHAIN = [
    "RegionLoader",
    "RasterGridLoader",
    "OsmLoader",
    "NetworkLoader",
    "SamplePointLoader",
    "PoiLoader",
    "OpenSpaceLoader",
    "NdviYearLoader",
    "GreennessLoader",
    "HeatSeasonLoader",
    "LandsatHotSeasonLoader",
    "S2HotSeasonLoader",
    "UrbanHeatLoader",
]


def _project_config(raster_path: Path) -> ProjectConfig:
    return make_project_config(
        name="test-las-palmas-via-resolver",
        # This integration fixture certifies the raster-native chain and uses
        # intentionally coarse 0.05-degree pixels. Pin that strategy instead
        # of inheriting the product's 100 m metric-grid default.
        aggregation=NativeGridAggregation(method="raster_pixels"),
        # The synthetic raster is at 0-0.5 degrees E: UTM zone 31. The default methodology
        # measures the region's area in this CRS, which must cover it.
        metric_crs=CRSReference(id="EPSG:32631"),
        population=make_population_source(
            params={
                "source_path": str(raster_path),
                "attribute_key": "population_total",
                "unit": "people",
                "validate_as_cog": False,  # synthetic raster; skip COG check
            },
        ),
    )


@pytest.mark.integration
def test_resolved_chain_is_the_full_mandatory_chain(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """OSM is mandatory, so a default project resolves to the full ingest chain
    [Region, RasterGrid, Osm, Network, SamplePoint, Poi, OpenSpace] — the
    accessibility Dijkstra is an indicator now, not a loader. Also preserves
    Codex M10.6.4 finding #1: no legacy loaders leak in.
    """
    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = _project_config(raster)

    args = resolve_apply_args(cfg, pb)

    names = [c.__name__ for c in args.loader_classes]
    assert names == FULL_CHAIN, f"resolver returned {names}; expected {FULL_CHAIN}"


@pytest.mark.integration
def test_resolved_sources_keys_cover_the_full_chain(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """The ``sources`` mapping uses the new integration_role keys and,
    with OSM mandatory, covers the full chain. No legacy ``grid_cells``
    or ``population`` slot."""
    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = _project_config(raster)

    args = resolve_apply_args(cfg, pb)

    expected = {
        "region",
        "raster_grid",
        "osm",
        "network",
        "sample_points",
        "poi",
        "open_space",
        "ndvi_year",
        "greenness",
        "heat_season",
        "landsat_hot_season",
        "s2_hot_season",
        "urban_heat",
    }
    assert set(args.sources.keys()) == expected, (
        f"sources keys {set(args.sources.keys())!r} != {expected!r}"
    )
    assert "grid_cells" not in args.sources and "population" not in args.sources
    assert expected <= set(args.params_by_role.keys())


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
    # Must NOT carry the legacy synthetic-grid ``cell_size_deg`` knob.
    assert "cell_size_deg" not in rg_params


@pytest.mark.integration
def test_street_network_config_maps_to_network_params(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """The typed ``ProjectConfig.street_network`` section maps directly into
    ``params_by_role["network"]`` (no 'override' dict), with resolver-owned
    ``target_crs`` derived from the project ``metric_crs`` and the topology
    knobs forwarded under the loader's field names."""
    from ghsci.settings import StreetNetworkConfig

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = make_project_config(
        name="test-street-network",
        population=make_population_source(
            params={
                "source_path": str(raster),
                "attribute_key": "population_total",
                "unit": "people",
                "validate_as_cog": False,
            },
        ),
        metric_crs=CRSReference(id="EPSG:25830"),
        # The default method builds legacy GHSCI's network with the OSMnx builder
        # whatever the project asks for (tests/unit/test_legacy_fold_plumbing.py);
        # this test is about the knobs of the other methods.
        methodology="legacy_v0",
        street_network=StreetNetworkConfig(
            simplify=True,
            retain_all=True,
            builder_backend="columnar_v1",
            fallback_to_legacy_on_compatibility_error=True,
        ),
    )

    args = resolve_apply_args(cfg, pb)
    np_ = args.params_by_role["network"]

    assert np_["profile"] == "ghsci_pedestrian"  # published-methodology default
    # target_crs is resolver-owned, derived from the project metric_crs.
    assert np_["target_crs"] == "EPSG:25830"
    # street_network knobs forwarded under the loader's field names.
    assert np_["apply_osmnx_simplify"] is True
    assert np_["retain_all"] is True
    assert np_["builder_backend"] == "columnar_v1"
    assert np_["fallback_to_legacy_on_compatibility_error"] is True
    assert "pbf_reader" not in np_
    # The destructive routing-graph consolidation knob is gone entirely.
    assert "intersection_tolerance_m" not in np_
    # The counting tolerance is an indicator seed, never a loader param.
    assert "intersection_count_tolerance_m" not in np_
    assert "overpass_cache_window" not in np_
    assert "overpass_date" not in np_
    assert "edge_filter_overrides" not in np_
    assert "overpass_filter_override" not in np_
    # resolver-owned identity present; no 'override' dict leakage.
    assert "feature_type_id" in np_
    assert "region_record_ref" in np_


@pytest.mark.integration
@pytest.mark.parametrize(
    ("pedestrian_sample_model", "resolved_origin_model"),
    [("network", "street_sample_points"), ("grid", "grid")],
)
def test_pedestrian_sample_model_reaches_sample_points_params(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId],
    tmp_path: Path,
    pedestrian_sample_model: str,
    resolved_origin_model: str,
) -> None:
    """Public pedestrian support resolves to the loader's internal parameter
    without affecting generic grid accessibility."""
    from ghsci.settings import StreetNetworkConfig

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = make_project_config(
        name="test-origin-model",
        population=make_population_source(
            params={
                "source_path": str(raster),
                "attribute_key": "population_total",
                "unit": "people",
                "validate_as_cog": False,
            },
        ),
        street_network=StreetNetworkConfig(
            pedestrian_sample_model=pedestrian_sample_model
        ),
    )

    sp = resolve_apply_args(cfg, pb).params_by_role["sample_points"]
    assert sp["origin_model"] == resolved_origin_model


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
        phase_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )
    # This test validates the population path (region + grid_cell + population
    # observations) lands via the resolver-produced params. OSM is mandatory so
    # the full chain is resolved, but here we run only the self-contained
    # population prefix — the OSM chain needs a real PBF and is exercised by the
    # auto-fetch integration test + e2e. The params/sources still come from the
    # real resolution.
    pop_prefix = [RegionLoader, RasterGridLoader]
    assert [c.__name__ for c in args.loader_classes[:2]] == [
        c.__name__ for c in pop_prefix
    ]
    runner.run(
        pop_prefix,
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

    # Raw-zone inventory: the chain recorded the raster it read (bounds
    # regions read no external files, so exactly one row).
    raw_assets = pb.file_asset.list_assets(zone="raw")
    assert [a.storage_uri for a in raw_assets] == [str(raster)]
    assert raw_assets[0].format == "geotiff"
    assert raw_assets[0].sha256
    assert raw_assets[0].size_bytes == raster.stat().st_size


# ---- Codex round-2 finding #1: indicator scheduling --------------


@pytest.mark.integration
def test_indicator_run_schedules_population_per_sqkm_after_ingest(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """``resolve_indicator_run_args`` MUST schedule ``population_per_sqkm``
    once the population chain has ingested — the planner's prior-state
    probes find the grid_cell features + ``population_total`` observations
    the loaders actually wrote.

    Codex M10.6.4 round-2 finding #1, reframed for the ingest/indicator
    run split: an indicator run after a successful population ingest that
    schedules zero population indicators is the same silent-loss failure.
    """
    from ghsci.orchestration.resolver import resolve_indicator_run_args

    _backend, pb, project_id, snapshot_id = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = _project_config(raster)

    args = resolve_apply_args(cfg, pb)
    runner = LoaderRunner(
        project_backend=pb,
        project_id=project_id,
        config_snapshot_id=snapshot_id,
        phase_run_id=RunId(uuid4()),
        scratch_dir=tmp_path / "scratch",
        registry=loader_registry,
    )
    # Self-contained population prefix (the OSM chain needs a real PBF;
    # see test_full_apply_via_resolver_writes_population_observations).
    runner.run(
        [RegionLoader, RasterGridLoader],
        sources=args.sources,
        params_by_role=args.params_by_role,
    )

    ind_args = resolve_indicator_run_args(cfg, pb)
    assert "population_per_sqkm" in ind_args.indicator_slugs, (
        f"indicator run resolved indicator_slugs={ind_args.indicator_slugs!r}; "
        "expected population_per_sqkm to be schedulable after the population "
        "ingest wrote grid_cell features + population_total observations."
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
    cfg = make_project_config(
        name="test-pop-defaults",
        population=make_population_source(
            params={
                "source_path": str(raster),
                "validate_as_cog": False,
            },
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
    cfg = make_project_config(
        name="test-pop-override",
        population=make_population_source(
            params={
                "source_path": str(raster),
                "attribute_key": "custom_key",
                "unit": "custom_unit",
                "validate_as_cog": False,
            },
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

    cfg = make_project_config(
        name="test-region-file",
        region=RegionFromFile(path=region_path, where='name == "alpha"'),
        population=make_population_source(
            params={
                "source_path": str(raster),
                "validate_as_cog": False,
            },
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
        static_config=canonical,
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

    cfg = make_project_config(
        name=f"test-region-{expected_kind}",
        region=region,
        population=make_population_source(
            params={
                "source_path": str(raster),
                "validate_as_cog": False,
            },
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
    cfg = make_project_config(
        name="test-region-place",
        region=RegionFromPlace(
            query="Las Palmas",
            country_code="ES",
            osm_type="relation",
            osm_id=123,
        ),
        population=make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False},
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
    """With OSM (mandatory), the resolver appends OsmLoader + NetworkLoader
    (+ SamplePoint/Poi/OpenSpace) to the chain and registers the matching
    source rows. The accessibility computation is an indicator now, so it has
    no loader/source slot."""

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake-pbf-bytes")

    cfg = make_project_config(
        name="osm-extension-test",
        codename="osm-test",
        population=make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False},
        ),
        osm=make_osm_source(params={"source_path": str(pbf)}),
    )
    args = resolve_apply_args(cfg, pb)
    chain = [c.__name__ for c in args.loader_classes]
    # Chain extends with OSM + Network (M10.7.1) AND SamplePoint + POI +
    # OpenSpace (M10.7.2). The accessibility Dijkstra is an indicator now.
    assert chain == [
        "RegionLoader",
        "RasterGridLoader",
        "OsmLoader",
        "NetworkLoader",
        "SamplePointLoader",
        "PoiLoader",
        "OpenSpaceLoader",
        "NdviYearLoader",
        "GreennessLoader",
        "HeatSeasonLoader",
        "LandsatHotSeasonLoader",
        "S2HotSeasonLoader",
        "UrbanHeatLoader",
    ], f"chain mismatch: {chain}"

    # Sources dict carries every new slot; params_by_role too.
    for slot in (
        "osm",
        "network",
        "sample_points",
        "poi",
        "open_space",
    ):
        assert slot in args.sources, f"sources missing {slot!r}"
        assert slot in args.params_by_role, f"params_by_role missing {slot!r}"
    assert args.params_by_role["osm"]["source_path"] == str(pbf)
    assert "feature_type_id" in args.params_by_role["network"]
    # The accessibility computation is no longer wired into params_by_role —
    # it reads project_config.indicators.overrides via the indicator-parameter
    # channel (resolve_indicator_run_args → params_by_slug) in the compute run.
    assert "accessibility" not in args.params_by_role
    assert "accessibility" not in args.sources


@pytest.mark.integration
def test_no_gtfs_config_does_not_schedule_gtfs_task_in_dag(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """Regression: a population + OSM project with NO GTFS source must
    not get a ``gtfs`` loader task in its run DAG.

    ``AccessibilityLoader`` declares ``gtfs`` as an OPTIONAL upstream
    (a transit-less project still produces walkable destinations). The
    resolver correctly omits ``GtfsLoader`` when ``sources.gtfs`` is
    empty — but ``build_apply_dag`` → ``topological_order`` used to
    re-add it from the global builtin registry (``GtfsLoader`` is always
    registered). The runner then failed that task ("loader 'gtfs'
    requires a registered data_source; none provided in sources") and
    the run fail-fast skipped RasterGrid + ~50 other ready tasks — only
    ``region`` was produced. The DAG must schedule ``region`` +
    ``raster_grid`` (which produce region + grid_cell features) and the
    non-transit accessibility chain, and NOT ``gtfs``."""
    from ghsci.orchestration import build_apply_dag
    from ghsci.storage.ids import RunId

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake")

    cfg = make_project_config(
        name="no-gtfs",
        codename="no-gtfs",
        population=make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False},
        ),
        osm=make_osm_source(params={"source_path": str(pbf)}),
        gtfs=[],  # no transit feed
    )
    args = resolve_apply_args(cfg, pb)
    # Resolver already excludes GtfsLoader from the chain + sources...
    assert "gtfs" not in args.sources
    assert "GtfsLoader" not in [c.__name__ for c in args.loader_classes]

    # ...and the DAG closure must NOT re-add it from the global registry.
    # (Apply DAGs are ingest-only — no indicator tasks.)
    plan = build_apply_dag(
        run_id=RunId(uuid4()),
        loader_classes=args.loader_classes,
        indicator_slugs=[],
    )
    dag_roles = [c.__loader_spec__.integration_role for c in plan.loader_classes]
    assert "gtfs" not in dag_roles, (
        f"GTFS-less project scheduled a gtfs task in the DAG: {dag_roles}"
    )
    # region + raster_grid (which produce region + grid_cell) and the
    # non-transit accessibility-feature chain are all scheduled.
    assert {"region", "raster_grid", "sample_points", "open_space"} <= set(dag_roles)
    # No gtfs loader_step task row either.
    gtfs_tasks = [
        t for t in plan.tasks if t.kind == "loader_step" and ".gtfs." in t.node_ref
    ]
    assert not gtfs_tasks, f"unexpected gtfs loader task(s): {gtfs_tasks}"


@pytest.mark.integration
def test_resolver_wires_gtfs_when_feed_configured(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """M10.7.3: when one or more GTFS feeds are configured under
    ``sources.gtfs``, the resolver appends GtfsLoader to the chain (it
    produces the ``pt_stop`` features the GTFS distance indicators consume),
    registers a ``gtfs`` source row, and forwards feed_paths +
    representative_date into the loader params. The chain grows from 7 to 8."""

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake-pbf-bytes")
    gtfs_zip = tmp_path / "feed.zip"
    gtfs_zip.write_bytes(b"fake-gtfs-zip")

    cfg = make_project_config(
        name="gtfs-extension-test",
        codename="gtfs-test",
        population=make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False},
        ),
        osm=make_osm_source(params={"source_path": str(pbf)}),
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
                    "legacy_no_direction_split": True,
                },
            ),
        ],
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
        "NdviYearLoader",
        "GreennessLoader",
        "HeatSeasonLoader",
        "LandsatHotSeasonLoader",
        "S2HotSeasonLoader",
        "UrbanHeatLoader",
        "GtfsLoader",
    ], f"chain mismatch: {chain}"
    assert "gtfs" in args.sources
    gtfs_params = args.params_by_role["gtfs"]
    assert gtfs_params["feed_paths"] == [str(gtfs_zip)]
    assert gtfs_params["representative_date"] == "20240515"
    assert gtfs_params["legacy_no_direction_split"] is True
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

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake")

    cfg = make_project_config(
        name="gtfs-bad",
        codename="gtfs-bad",
        population=make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False},
        ),
        osm=make_osm_source(params={"source_path": str(pbf)}),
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
    )
    with pytest.raises(UnresolvableConfigError, match="source_path"):
        resolve_apply_args(cfg, pb)


@pytest.mark.integration
def test_family_3_composites_scheduled_when_osm_chain_wired(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """M10.7.4: Family 3 composites (sp_daily_living_score,
    sp_walkability_index, local_walkability) auto-schedule when the full
    accessibility-feature chain runs. They have indicator-to-indicator
    dependencies that bottom out in the scalar accessibility producers
    (sp_distance_*_m, sp_local_nh_avg_*), which are themselves schedulable
    because their FeatureInput/ObservationInput leaves (network, sample_point,
    poi, open_space, grid_cell, population_total) are produced by the resolved
    ingest chain.

    Post run-split note: apply runs no longer schedule indicators, so this
    exercises the planner directly against the resolved chain — the
    spec-consistency guarantee (loader ``produces_*`` declarations satisfy the
    producers' leaves, which satisfy the composites transitively) that makes the
    same slugs schedulable in the indicator run after a real ingest."""
    from ghsci.orchestration.resolver import _resolve_schedulable_indicator_slugs

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake")

    cfg = make_project_config(
        name="family3-test",
        codename="fam3",
        population=make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False},
        ),
        osm=make_osm_source(params={"source_path": str(pbf)}),
    )
    args = resolve_apply_args(cfg, pb)
    scheduled = set(
        _resolve_schedulable_indicator_slugs(
            loader_classes=args.loader_classes,
            project_backend=pb,
            params_by_role=args.params_by_role,
        )
    )
    # Family 3 composites — all three should appear in the planner's
    # schedulable set when the full chain is wired.
    expected_family_3 = {
        "sp_daily_living_score",
        "sp_walkability_index",
        "local_walkability",
    }
    missing = expected_family_3 - scheduled
    assert not missing, f"Family 3 composites missing from planner: {missing}"


@pytest.mark.integration
def test_accessibility_feature_types_registered_when_osm_configured(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """Companion to the above: when OSM IS configured, every
    accessibility-chain feature type lands in the catalog. Together
    they pin the conditional-registration contract."""

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake")

    cfg = make_project_config(
        name="osm-ftype-test",
        codename="osm-ft",
        population=make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False},
        ),
        osm=make_osm_source(params={"source_path": str(pbf)}),
    )
    resolve_apply_args(cfg, pb)
    registered = {ft.type_slug for ft in pb.feature_type.list()}
    for slug in ("sample_point", "poi", "open_space", "pt_stop"):
        assert slug in registered, f"expected feature_type {slug!r} registered"


@pytest.mark.integration
def test_gtfs_feeds_with_different_days_keep_their_own(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """Timetables that share no week are each measured on their own days: the
    second feed's date is neither dropped nor replaced by the first's."""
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

    cfg = make_project_config(
        name="multi-gtfs",
        codename="multi-gtfs",
        population=make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False},
        ),
        osm=make_osm_source(params={"source_path": str(pbf)}),
        gtfs=[
            _gtfs_entry(feed_a, "20240515"),
            _gtfs_entry(feed_b, "20240603"),
        ],
    )
    gtfs_params = resolve_apply_args(cfg, pb).params_by_role["gtfs"]
    feed_a_path, feed_b_path = gtfs_params["feed_paths"]
    assert "representative_date" not in gtfs_params
    assert "auto_days_year" not in gtfs_params
    assert gtfs_params["feed_dates"] == {
        feed_a_path: {"representative_date": "20240515", "date_range": None},
        feed_b_path: {"representative_date": "20240603", "date_range": None},
    }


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
def test_a_gtfs_entry_without_days_gets_them_picked(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """An entry that states no days does not inherit the first entry's: its days
    are picked from its timetable around the target year, and the entry that
    states its days keeps them."""
    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"x")
    feed_a = tmp_path / "a.zip"
    feed_b = tmp_path / "b.zip"
    feed_a.write_bytes(b"a")
    feed_b.write_bytes(b"b")

    cfg = make_project_config(
        name="omitted-date",
        codename="omit",
        population=make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False},
        ),
        osm=make_osm_source(params={"source_path": str(pbf)}),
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
                params={"source_path": str(feed_b)},
            ),
        ],
    )
    gtfs_params = resolve_apply_args(cfg, pb).params_by_role["gtfs"]
    feed_a_path, _feed_b_path = gtfs_params["feed_paths"]
    assert "representative_date" not in gtfs_params
    assert gtfs_params["feed_dates"] == {
        feed_a_path: {"representative_date": "20240515", "date_range": None}
    }
    assert gtfs_params["auto_days_year"] == cfg.target_year


@pytest.mark.integration
def test_gtfs_loader_source_selector_rejects_symlink(tmp_path: Path) -> None:
    """Round-2 I1: GtfsLoader.source_selector refuses to follow
    a symlink. A symlink in feed_paths could be swapped to point at
    a different file mid-life and the fingerprint over the target's
    bytes would silently shift lineage."""
    from ghsci.loaders.builtins.gtfs import GtfsLoader

    real = tmp_path / "real.zip"
    real.write_bytes(b"some gtfs bytes")
    link = tmp_path / "link.zip"
    link.symlink_to(real)

    with pytest.raises(ValueError, match="symlink"):
        GtfsLoader.source_selector({"feed_paths": [str(link)]})


@pytest.mark.integration
def test_gtfs_loader_source_selector_changes_when_bytes_change(
    tmp_path: Path,
) -> None:
    """Idempotency contract: the fingerprint must change when any
    feed's bytes change. Pins the SHA-256-over-bytes guarantee."""
    from ghsci.loaders.builtins.gtfs import GtfsLoader

    feed = tmp_path / "feed.zip"
    feed.write_bytes(b"v1 bytes")
    fp_v1 = GtfsLoader.source_selector({"feed_paths": [str(feed)]})
    feed.write_bytes(b"v2 bytes - same path, different content")
    fp_v2 = GtfsLoader.source_selector({"feed_paths": [str(feed)]})
    assert fp_v1 != fp_v2


@pytest.mark.integration
def test_gtfs_rejects_a_divergent_apply_window_knob_across_feeds(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """Round-4 GTFS optional-knob divergence: the apply-window knobs
    (time_window, date_range, service_days, route_types, agency_ids,
    interpolate_stop_times, legacy_no_direction_split) must match across
    entries. v1 runs ONE GtfsLoader invocation over every feed, taking the
    knobs from entry #1 — so a divergent value on entry #2 was being silently
    dropped. Now it raises.

    The guard is generic over ``_GTFS_APPLY_WINDOW_KNOBS``; ``time_window``
    stands in for all of them here. (It used to be exercised via
    ``threshold_class``, which has since been deleted as a no-op.)"""
    from ghsci.orchestration.resolver import UnresolvableConfigError

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"x")
    feed_a = tmp_path / "a.zip"
    feed_b = tmp_path / "b.zip"
    feed_a.write_bytes(b"a")
    feed_b.write_bytes(b"b")

    def _gtfs(path: Path, window: str) -> SourceSelection:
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
                "time_window": window,
            },
        )

    cfg = make_project_config(
        name="multi-window",
        codename="multi-window",
        population=make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False},
        ),
        osm=make_osm_source(params={"source_path": str(pbf)}),
        gtfs=[
            _gtfs(feed_a, "weekday_am_peak"),
            _gtfs(feed_b, "weekday_pm_peak"),  # divergent
        ],
    )
    with pytest.raises(UnresolvableConfigError, match="time_window") as caught:
        resolve_apply_args(cfg, pb)
    assert caught.value.context["error_code"] == "gtfs_service_day_invalid"


# ---- Region buffer (edge-effect mitigation) ----------------------


def _osm_buffer_config(
    raster: Path, pbf: Path, *, buffer_m: float, gtfs: Path | None = None
) -> Any:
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
    return make_project_config(
        name="buffer-test",
        codename="buffer",
        buffer_m=buffer_m,
        population=make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False},
        ),
        osm=make_osm_source(params={"source_path": str(pbf)}),
        gtfs=gtfs_sources,
    )


@pytest.mark.integration
def test_buffer_points_acquisition_loaders_at_buffered_region(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """With ``region.buffer_m > 0``: the region params carry the buffer (in
    ``metric_crs``), acquisition layers including population/grid read
    ``project_region_buffered`` for Explore, and raster_grid keeps analysis
    relationships on the unbuffered ``project_region`` for Results."""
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
        _osm_buffer_config(raster, pbf, buffer_m=1600.0, gtfs=gtfs), pb
    )

    region_params = args.params_by_role["region"]
    assert region_params["buffer_m"] == 1600.0
    assert region_params["buffer_crs"] == "EPSG:32633"

    # Every acquisition loader that clips to the region polygon — including GTFS
    # (transit stops) — reads the buffered region.
    for slot in ("network", "sample_points", "poi", "open_space", "gtfs"):
        assert (
            args.params_by_role[slot]["region_record_ref"]
            == REGION_BUFFERED_SOURCE_RECORD_REF
        ), f"{slot} should read the buffered region"

    assert (
        args.params_by_role["raster_grid"]["region_record_ref"]
        == REGION_BUFFERED_SOURCE_RECORD_REF
    )
    assert (
        args.params_by_role["raster_grid"]["analysis_region_record_ref"]
        == REGION_SOURCE_RECORD_REF
    )

    # The OSM fetch AOI is no longer wired at plan time. OsmLoader derives it
    # at run time from the resolved (buffered) region geometry for EVERY region
    # kind — see OsmLoader.resolve_runtime_params and its unit test — so the
    # resolver leaves operator-supplied params untouched here.
    assert "aoi_bbox" not in args.params_by_role["osm"]


@pytest.mark.integration
def test_no_buffer_keeps_acquisition_loaders_on_analysis_region(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """Unbuffered (``region.buffer_m=0``, explicitly disabling the 1600 m
    default): no buffer params on the region, and the acquisition loaders read
    the unbuffered analysis region."""
    from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    pbf = tmp_path / "fake.pbf"
    pbf.write_bytes(b"fake")

    # Legacy GHSCI 4.16 stated explicitly: no longer the default (ADR 0021).
    config = _osm_buffer_config(raster, pbf, buffer_m=0.0).model_copy(
        update={
            "methodology": "legacy_v4_16",
            "aggregation": LegacyGridAggregation(method="legacy_grid"),
        }
    )
    args = resolve_apply_args(config, pb)

    region_params = args.params_by_role["region"]
    assert (
        region_params["buffer_m"] == 0.0
    )  # passed explicitly (loader default is 1600)
    # Nothing to buffer, so no corner shape; legacy_v4_16 measures the region's
    # area in the metric CRS, buffer or not, so it is sent for that.
    assert "buffer_quad_segs" not in region_params
    assert region_params["planar_area"] is True
    assert region_params["buffer_crs"] == "EPSG:32633"

    for slot in ("network", "sample_points", "poi", "open_space"):
        assert (
            args.params_by_role[slot]["region_record_ref"] == REGION_SOURCE_RECORD_REF
        )
    assert (
        args.params_by_role["raster_grid"]["region_record_ref"]
        == REGION_SOURCE_RECORD_REF
    )
    assert (
        args.params_by_role["raster_grid"]["analysis_region_record_ref"]
        == REGION_SOURCE_RECORD_REF
    )
    assert args.params_by_role["osm"].get("aoi_bbox") is None


@pytest.mark.integration
def test_resolver_forwards_accessibility_pipeline_sections(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """The typed accessibility-pipeline sections (sample_points / accessibility /
    poi) map directly into params_by_role — per-project POI redefinition and
    routing knobs are config. (Open space's only config knob is its filter
    threshold, which the resolver forwards alongside its identity + metric_crs.)
    Resolver-owned identity is set by the
    resolver and is *structurally* unreachable from
    the typed config (``extra="forbid"`` has no such field)."""
    from pydantic import ValidationError

    from ghsci.settings import (
        IndicatorSettings,
        PoiConfig,
        SamplePointsConfig,
    )

    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    cfg = make_project_config(
        population=make_population_source(
            params={"source_path": str(raster), "validate_as_cog": False}
        ),
        sample_points=SamplePointsConfig(interval_m=50.0, clip_to_grid_cells=True),
        indicators=IndicatorSettings(
            overrides={
                "sp_distance_fresh_food_market_m": {"accessibility_distance_m": 500.0},
                "sp_local_nh_avg_pop_density": {
                    "density_buffer_m": 800.0,
                    "intersection_count_tolerance_m": 12.0,
                },
            }
        ),
        poi=PoiConfig(layer2_overlay_path="/tmp/destinations_overlay.yaml"),
    )

    args = resolve_apply_args(cfg, pb)

    sp = args.params_by_role["sample_points"]
    assert sp["interval_m"] == 50.0
    assert sp["clip_to_grid_cells"] is True
    assert "feature_type_id" in sp  # resolver-owned identity present

    # The accessibility computation is no longer a loader, so it has no
    # params_by_role entry. Its config flows to the producer indicators via the
    # generic per-indicator channel (``indicator_params_by_slug``).
    assert "accessibility" not in args.params_by_role
    from ghsci.indicators.config import indicator_params_by_slug

    by_slug = indicator_params_by_slug(
        cfg,
        [
            "sp_distance_fresh_food_market_m",
            "sp_local_nh_avg_pop_density",
        ],
    )
    assert (
        by_slug["sp_distance_fresh_food_market_m"]["accessibility_distance_m"] == 500.0
    )
    dens = by_slug["sp_local_nh_avg_pop_density"]
    assert dens["density_buffer_m"] == 800.0
    assert dens["intersection_count_tolerance_m"] == 12.0

    poi = args.params_by_role["poi"]
    assert poi["layer2_overlay_path"] == "/tmp/destinations_overlay.yaml"
    assert "feature_type_id" in poi

    # Open space has no config section — the resolver wires only identity +
    # metric_crs; the removed v2 knobs are structurally absent.
    osp = args.params_by_role["open_space"]
    assert "feature_type_id" in osp
    assert "metric_crs" in osp
    assert "base_taxonomy" not in osp
    assert "overlay_path" not in osp

    # Resolver-owned keys are structurally unreachable from the typed config.
    with pytest.raises(ValidationError):
        PoiConfig(feature_type_id="HACK")  # type: ignore[call-arg]


@pytest.mark.integration
def test_gtfs_window_knobs_that_mean_the_same_thing_do_not_block_apply() -> None:
    """The cross-feed agreement check compares raw values, so IDENTICAL configs raised
    UnresolvableConfigError: `service_days` is semantically a SET (consumed as
    `weekday_column(d) in days`), and a sequence arrives as a tuple from a Python-authored
    config but as a list from a JSON snapshot round-trip. Neither difference means anything
    to the loader, so neither may block an apply."""
    from ghsci.orchestration.resolver.apply_resolution import _comparable_knob

    # A reordered service_days is the same analysis.
    assert _comparable_knob("service_days", ["monday", "tuesday"]) == _comparable_knob(
        "service_days", ["tuesday", "monday"]
    )
    # ...and so is a reordered route_types / agency_ids. Both are consumed as pure
    # membership tests (`routes["route_type"].isin(...)`, gtfs-kit's
    # `restrict_to_agencies`), so order carries no meaning — yet only `service_days` was
    # registered as set-valued, and two feeds declaring [3, 0] and [0, 3] raised.
    assert _comparable_knob("route_types", [3, 0]) == _comparable_knob(
        "route_types", [0, 3]
    )
    assert _comparable_knob("agency_ids", ["b", "a"]) == _comparable_knob(
        "agency_ids", ["a", "b"]
    )
    # A tuple and a JSON list are the same range.
    assert _comparable_knob("date_range", ("20230405", "20230605")) == _comparable_knob(
        "date_range", ["20230405", "20230605"]
    )
    # But genuinely different values still differ.
    assert _comparable_knob("service_days", ["monday"]) != _comparable_knob(
        "service_days", ["tuesday"]
    )
    assert _comparable_knob("route_types", [3]) != _comparable_knob("route_types", [0])
    # date_range is an ORDERED pair, not a set — swapping its ends is a different
    # (invalid) window and must still be caught.
    assert _comparable_knob("date_range", ["20230405", "20230605"]) != _comparable_knob(
        "date_range", ["20230605", "20230405"]
    )
    assert _comparable_knob("date_range", ["20230405", "20230605"]) != _comparable_knob(
        "date_range", ["20230405", "20230606"]
    )


@pytest.mark.integration
def test_heat_season_is_provisioned_and_run(
    project_backend: tuple[Any, Any, ProjectId, ConfigSnapshotId], tmp_path: Path
) -> None:
    """Every project runs heat's season: its feature type and source are provisioned."""
    _backend, pb, _pid, _snap = project_backend
    raster = tmp_path / "ras.tif"
    _make_synthetic_cog(raster)
    args = resolve_apply_args(_project_config(raster), pb)
    assert pb.feature_type.get_by_slug("heat_season").type_slug == "heat_season"
    assert "heat_season" in args.sources
