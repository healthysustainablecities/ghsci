"""Tier 2 — ``validate_static_apply_config`` sandbox + canonicalisation.

Per the M10.7.1 review (security finding 2): when ``uploads_dir`` is
set, both the population raster AND the OSM PBF must be staged through
``_stage_source_file`` so any source-path that resolves outside the
sandbox or via a symlink is rejected up-front. Without OSM staging,
an attacker-controlled PBF path bypasses the sandbox the population
raster respects.
"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import box

from ghsci.orchestration.resolver import (
    UnresolvableConfigError,
    validate_static_apply_config,
)
from ghsci.settings import (
    CountryReference,
    CRSReference,
    ProjectConfig,
    ProjectSources,
    RegionFromBounds,
    RegionFromFile,
    RegionFromPlace,
    SourceSelection,
)
from ghsci.settings.metadata import DatasetMetadata


def _make_pop_raster(path: Path) -> None:
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    transform = from_origin(0.0, 0.2, 0.1, 0.1)
    profile = {
        "driver": "GTiff",
        "height": 2,
        "width": 2,
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:4326",
        "transform": transform,
    }
    pixels = np.array([[100.0, 200.0], [300.0, 400.0]], dtype="float32")
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(pixels, 1)


def _config(pop_path: Path, osm_path: Path | None) -> ProjectConfig:
    sources_kwargs = {
        "population": SourceSelection(
            loader="ghs_pop_loader",
            preset="ghs_pop_2023a",
            params={"source_path": str(pop_path), "validate_as_cog": False},
        ),
    }
    if osm_path is not None:
        sources_kwargs["osm"] = SourceSelection(
            loader="osm_loader",
            preset=None,
            metadata=DatasetMetadata(
                title="OSM PBF (test)",
                attribution="© OpenStreetMap contributors",
                license="ODbL",
                citations=["OpenStreetMap"],
            ),
            params={"source_path": str(osm_path)},
        )
    return ProjectConfig(
        name="sandbox-test",
        codename="sandbox-test",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="ES"),
        sources=ProjectSources(**sources_kwargs),
    )


@pytest.mark.unit
def test_validate_returns_named_result_with_osm_canonical_when_osm_set(
    tmp_path: Path,
) -> None:
    """The named result carries OSM params iff ``sources.osm`` is configured."""
    pop = tmp_path / "pop.tif"
    osm = tmp_path / "fake.pbf"
    _make_pop_raster(pop)
    osm.write_bytes(b"fake pbf bytes")

    cfg_with = _config(pop, osm)
    result = validate_static_apply_config(cfg_with)
    assert result.canonical_pop_params["source_path"] == str(pop)
    assert result.canonical_osm_params is not None
    assert result.canonical_osm_params["source_path"] == str(osm)
    assert result.content_sha256 is None  # No staging without uploads_dir

    cfg_without = _config(pop, None)
    result2 = validate_static_apply_config(cfg_without)
    assert result2.canonical_pop_params["source_path"] == str(pop)
    assert result2.canonical_osm_params is None


@pytest.mark.unit
def test_place_region_apply_requires_osm_pin(tmp_path: Path) -> None:
    pop = tmp_path / "pop.tif"
    _make_pop_raster(pop)
    cfg = _config(pop, None).model_copy(
        update={"region": RegionFromPlace(query="Las Palmas", country_code="ES")}
    )
    with pytest.raises(UnresolvableConfigError, match="osm_type and osm_id"):
        validate_static_apply_config(cfg)


@pytest.mark.unit
def test_pinned_place_region_apply_is_valid(tmp_path: Path) -> None:
    pop = tmp_path / "pop.tif"
    _make_pop_raster(pop)
    cfg = _config(pop, None).model_copy(
        update={
            "region": RegionFromPlace(
                query="Las Palmas",
                country_code="ES",
                osm_type="relation",
                osm_id=123,
            )
        }
    )
    result = validate_static_apply_config(cfg)
    assert result.canonical_pop_params["source_path"] == str(pop)
    assert result.canonical_osm_params is None
    assert result.content_sha256 is None


@pytest.mark.unit
def test_uploads_dir_set_stages_both_pop_and_osm(tmp_path: Path) -> None:
    """When uploads_dir is set: BOTH the pop raster and the OSM PBF
    are copied into staging_dir, returned source_paths point at the
    staged copies, and content_sha256 covers the concatenated hashes
    of both files."""
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    pop = uploads / "pop.tif"
    osm = uploads / "fake.pbf"
    _make_pop_raster(pop)
    osm.write_bytes(b"fake pbf bytes")

    cfg = _config(pop, osm)
    result = validate_static_apply_config(cfg, uploads_dir=uploads, staging_dir=staging)
    assert result.canonical_pop_params["source_path"] != str(pop)  # Was replaced
    assert Path(result.canonical_pop_params["source_path"]).is_relative_to(staging)
    assert result.canonical_osm_params is not None
    assert result.canonical_osm_params["source_path"] != str(osm)
    assert Path(result.canonical_osm_params["source_path"]).is_relative_to(staging)
    assert result.content_sha256 is not None
    # Identity changes if EITHER source's bytes change.
    osm.write_bytes(b"DIFFERENT bytes")
    result2 = validate_static_apply_config(
        cfg, uploads_dir=uploads, staging_dir=staging
    )
    assert result.content_sha256 != result2.content_sha256, (
        "content_sha256 should change when OSM bytes change — "
        "OSM staging not folded into the apply identity"
    )


@pytest.mark.unit
def test_uploads_dir_rejects_osm_source_path_outside_sandbox(tmp_path: Path) -> None:
    """The OSM PBF gets the SAME path-escape rejection the population
    raster does. An OSM source_path that resolves outside uploads_dir
    is rejected with UnresolvableConfigError."""
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    pop = uploads / "pop.tif"
    _make_pop_raster(pop)
    # OSM PBF OUTSIDE the sandbox.
    osm_outside = tmp_path / "outside.pbf"
    osm_outside.write_bytes(b"outside")

    cfg = _config(pop, osm_outside)
    with pytest.raises(UnresolvableConfigError, match="outside"):
        validate_static_apply_config(cfg, uploads_dir=uploads, staging_dir=staging)


@pytest.mark.unit
def test_uploads_dir_rejects_osm_symlink_pointing_outside(tmp_path: Path) -> None:
    """Symlink-escape via the OSM source_path also rejected — same
    TOCTOU class the population path closes."""
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    pop = uploads / "pop.tif"
    _make_pop_raster(pop)
    osm_outside = tmp_path / "outside.pbf"
    osm_outside.write_bytes(b"outside")
    sneaky = uploads / "sneaky.pbf"
    sneaky.symlink_to(osm_outside)

    cfg = _config(pop, sneaky)
    with pytest.raises(UnresolvableConfigError, match="symlink|outside"):
        validate_static_apply_config(cfg, uploads_dir=uploads, staging_dir=staging)


@pytest.mark.unit
def test_uploads_dir_off_does_not_stage(tmp_path: Path) -> None:
    """Dev-mode (uploads_dir=None) skips staging. Returned paths are
    the raw operator-supplied paths; content_sha256 is None."""
    pop = tmp_path / "pop.tif"
    osm = tmp_path / "osm.pbf"
    _make_pop_raster(pop)
    osm.write_bytes(b"fake")

    cfg = _config(pop, osm)
    result = validate_static_apply_config(cfg)
    assert result.canonical_pop_params["source_path"] == str(pop)
    assert result.canonical_osm_params is not None
    assert result.canonical_osm_params["source_path"] == str(osm)
    assert result.content_sha256 is None


@pytest.mark.unit
def test_uploads_dir_stages_region_file_and_hashes_content(tmp_path: Path) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    pop = uploads / "pop.tif"
    region = uploads / "region.gpkg"
    _make_pop_raster(pop)
    gpd.GeoDataFrame(
        {"name": ["alpha"]}, geometry=[box(0.0, 0.0, 1.0, 1.0)], crs="EPSG:4326"
    ).to_file(region, driver="GPKG")

    cfg = _config(pop, None).model_copy(
        update={"region": RegionFromFile(path=region, where='name == "alpha"')}
    )
    result = validate_static_apply_config(cfg, uploads_dir=uploads, staging_dir=staging)

    assert result.canonical_region_params is not None
    assert result.canonical_region_params["path"] != str(region)
    assert Path(result.canonical_region_params["path"]).is_relative_to(staging)
    assert result.canonical_region_params["where"] == 'name == "alpha"'
    assert result.canonical_region_params["source_crs"] == "EPSG:4326"
    assert len(result.staged_paths) == 2  # population + region
    assert result.content_sha256 is not None

    region.unlink()
    gpd.GeoDataFrame(
        {"name": ["alpha"]}, geometry=[box(0.0, 0.0, 2.0, 2.0)], crs="EPSG:4326"
    ).to_file(region, driver="GPKG")
    changed = validate_static_apply_config(
        cfg, uploads_dir=uploads, staging_dir=staging
    )
    assert result.content_sha256 != changed.content_sha256


@pytest.mark.unit
def test_uploads_dir_rejects_region_path_outside_sandbox(tmp_path: Path) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    pop = uploads / "pop.tif"
    region = tmp_path / "outside.gpkg"
    _make_pop_raster(pop)
    gpd.GeoDataFrame(
        {"name": ["alpha"]}, geometry=[box(0.0, 0.0, 1.0, 1.0)], crs="EPSG:4326"
    ).to_file(region, driver="GPKG")
    cfg = _config(pop, None).model_copy(update={"region": RegionFromFile(path=region)})

    with pytest.raises(UnresolvableConfigError, match="outside"):
        validate_static_apply_config(cfg, uploads_dir=uploads, staging_dir=staging)


@pytest.mark.unit
def test_uploads_dir_rejects_region_shapefile_upload(tmp_path: Path) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    pop = uploads / "pop.tif"
    region = uploads / "region.shp"
    _make_pop_raster(pop)
    region.write_bytes(b"not actually read because extension is rejected")
    cfg = _config(pop, None).model_copy(update={"region": RegionFromFile(path=region)})

    with pytest.raises(UnresolvableConfigError, match="single-file vector formats"):
        validate_static_apply_config(cfg, uploads_dir=uploads, staging_dir=staging)
