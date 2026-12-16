"""Tier 2 — ``validate_static_apply_config`` sandbox + canonicalisation.

Per the M10.7.1 review (security finding 2): when ``uploads_dir`` is
set, both the population raster AND the OSM PBF must be staged through
``stage_source_file`` so any source-path that resolves outside the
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
    StaticApplyConfigResult,
    UnresolvableConfigError,
    validate_static_apply_config,
)
from ghsci.settings import (
    ProjectConfig,
    ProjectSources,
    RegionFromFile,
    RegionFromPlace,
    SourceSelection,
)
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.settings.metadata import DatasetMetadata
from ghsci.testing import (
    make_osm_source,
    make_population_source,
    make_project_config,
    make_project_sources,
)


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


def _osm_metadata() -> DatasetMetadata:
    return DatasetMetadata(
        title="OSM PBF (test)",
        attribution="© OpenStreetMap contributors",
        license="ODbL",
        citations=["OpenStreetMap"],
    )


def _gtfs_source(path: Path, **param_overrides: object) -> SourceSelection:
    params: dict[str, object] = {
        "source_path": str(path),
        "representative_date": "20240515",
        **param_overrides,
    }
    return SourceSelection(
        loader="gtfs_loader",
        preset=None,
        metadata=DatasetMetadata(
            title="Test GTFS feed",
            attribution="Test agency",
            license="CC-BY-4.0",
            citations=["Test agency 2024"],
        ),
        params={k: v for k, v in params.items() if v is not None},
    )


def _config(pop_path: Path, osm_path: Path | None) -> ProjectConfig:
    """OSM is mandatory, so it's always present. ``osm_path`` selects the mode:
    a path ⇒ Mode A (operator PBF, staged through the sandbox — the security
    path); ``None`` ⇒ Mode B (download, no local file to stage)."""
    osm = (
        make_osm_source(params={"source_path": str(osm_path)})
        if osm_path is not None
        else make_osm_source()
    )
    return make_project_config(
        name="sandbox-test",
        codename="sandbox-test",
        population=make_population_source(
            params={"source_path": str(pop_path), "validate_as_cog": False}
        ),
        osm=osm,
    )


@pytest.mark.unit
def test_validate_returns_osm_canonical_for_both_modes(tmp_path: Path) -> None:
    """OSM is mandatory, so the named result always carries OSM params. Mode A
    (operator PBF) carries ``source_path``; Mode B (download) carries the
    extract provider instead."""
    pop = tmp_path / "pop.tif"
    osm = tmp_path / "fake.pbf"
    _make_pop_raster(pop)
    osm.write_bytes(b"fake pbf bytes")

    # Mode A — operator PBF.
    result = validate_static_apply_config(_config(pop, osm))
    assert result.canonical_pop_params["source_path"] == str(pop)
    assert result.canonical_osm_params["source_path"] == str(osm)
    assert result.content_sha256 is None  # No staging without uploads_dir

    # Mode B — download; still produces canonical osm params, no source_path.
    result2 = validate_static_apply_config(_config(pop, None))
    assert result2.canonical_pop_params["source_path"] == str(pop)
    assert "source_path" not in result2.canonical_osm_params
    assert result2.canonical_osm_params["osm_extract_source"] == "Geofabrik"


@pytest.mark.unit
def test_population_upload_provenance_stripped_from_canonical_params(
    tmp_path: Path,
) -> None:
    """UI-only upload provenance (original_filename/size_bytes) rides in the
    population params so the upload field can re-show the file, but must NOT
    reach the raster loader (``RasterGridLoaderParams`` is ``extra='forbid'``)
    nor perturb the apply identity. The resolver strips it."""
    pop = tmp_path / "pop.tif"
    _make_pop_raster(pop)
    config = make_project_config(
        name="prov",
        codename="prov",
        population=make_population_source(
            params={
                "source_path": str(pop),
                "validate_as_cog": False,
                "original_filename": "my-ghspop-crop.tif",
                "size_bytes": 12345,
            }
        ),
        osm=make_osm_source(),
    )
    result = validate_static_apply_config(config)
    assert result.canonical_pop_params["source_path"] == str(pop)
    assert "original_filename" not in result.canonical_pop_params
    assert "size_bytes" not in result.canonical_pop_params


@pytest.mark.unit
def test_stale_lattice_keys_stripped_from_canonical_params(tmp_path: Path) -> None:
    """Lattice knobs left in ``sources.population.params`` by an older draft
    must be stripped — they would otherwise override the typed ``aggregation``
    section in the resolver's last-wins spread. ``active_grid_name`` was
    missing from the strip list and is the regression pinned here."""
    pop = tmp_path / "pop.tif"
    _make_pop_raster(pop)
    config = make_project_config(
        name="stale",
        codename="stale",
        population=make_population_source(
            params={
                "source_path": str(pop),
                "validate_as_cog": False,
                "grid_method": "canonical",
                "grid_size_m": 9999.0,
                "active_grid_name": "stale_lattice",
            }
        ),
        osm=make_osm_source(),
    )
    result = validate_static_apply_config(config)
    for stale in ("grid_method", "grid_size_m", "grid_crs", "active_grid_name"):
        assert stale not in result.canonical_pop_params


@pytest.mark.unit
def test_missing_population_source_path_raises_actionable_error() -> None:
    """A project with no population raster yet must fail apply with a clear,
    actionable message (a typed 4xx, not a 500) telling the user to upload one."""
    config = make_project_config(
        name="no-raster",
        codename="no-raster",
        population=make_population_source(params={}),  # no source_path yet
        osm=make_osm_source(),
    )
    with pytest.raises(UnresolvableConfigError, match="population raster") as caught:
        validate_static_apply_config(config)
    # The failure screen links the refusal to its settings section.
    assert caught.value.context["error_code"] == "population_source_invalid"


@pytest.mark.unit
def test_project_sources_requires_osm() -> None:
    """OSM is a mandatory source — a ProjectSources without it fails to
    construct (structural enforcement, no population-only mode)."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="osm"):
        ProjectSources(
            population=SourceSelection(
                loader="raster_grid_loader", preset="ghs_pop_2023a"
            )
        )


@pytest.mark.unit
def test_osm_source_without_metadata_rejected() -> None:
    """A preset-less OSM source must carry provenance metadata (the UI supplies
    a fixed OSM constant) — without it, validation fails. Locks in the
    frontend companion fix."""
    from pydantic import ValidationError

    # With metadata → valid.
    SourceSelection(
        loader="osm_loader",
        preset=None,
        metadata=_osm_metadata(),
        params={"osm_extract_source": "Geofabrik"},
    )
    # Without metadata → rejected.
    with pytest.raises(ValidationError, match="metadata"):
        SourceSelection(
            loader="osm_loader",
            preset=None,
            params={"osm_extract_source": "Geofabrik"},
        )


@pytest.mark.unit
def test_place_region_apply_requires_osm_pin(tmp_path: Path) -> None:
    pop = tmp_path / "pop.tif"
    _make_pop_raster(pop)
    cfg = _config(pop, None).model_copy(
        update={"region": RegionFromPlace(query="Las Palmas", country_code="ES")}
    )
    with pytest.raises(UnresolvableConfigError, match="osm_type and osm_id") as caught:
        validate_static_apply_config(cfg)
    # The failure screen links the refusal to its settings section.
    assert caught.value.context["error_code"] == "region_source_invalid"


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
    # OSM is mandatory; Mode B (download) carries the extract provider.
    assert result.canonical_osm_params["osm_extract_source"] == "Geofabrik"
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
    with pytest.raises(UnresolvableConfigError, match="outside") as caught:
        validate_static_apply_config(cfg, uploads_dir=uploads, staging_dir=staging)
    # The failure screen links the refusal to its settings section.
    assert caught.value.context["error_code"] == "osm_source_invalid"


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
def test_uploads_dir_stages_the_custom_areas_file_and_hashes_it(tmp_path: Path) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    pop = uploads / "pop.tif"
    areas = uploads / "areas.geojson"
    _make_pop_raster(pop)
    areas.write_text("{}")

    def resolve() -> StaticApplyConfigResult:
        return validate_static_apply_config(
            _config(pop, None).model_copy(
                update={
                    "custom_areas": CustomAreasConfig(
                        path=str(areas),
                        original_filename="barrios.geojson",
                        name_column="barrio",
                    )
                }
            ),
            uploads_dir=uploads,
            staging_dir=staging,
        )

    result = resolve()
    params = result.canonical_custom_areas_params
    assert params is not None
    assert set(params) == {
        "source_path",
        "name_column",
        "layer",
        "where",
        "source_crs",
    }  # the upload's name stays out
    assert params["name_column"] == "barrio"
    assert Path(params["source_path"]).is_relative_to(staging)
    assert params["source_path"] in result.staged_paths

    areas.write_text('{"changed": true}')
    assert resolve().content_sha256 != result.content_sha256


@pytest.mark.parametrize("sandboxed", [False, True])
@pytest.mark.unit
def test_a_bundled_custom_areas_file_canonicalises_like_the_region(
    tmp_path: Path, sandboxed: bool
) -> None:
    """A ``package://`` locator resolves to the shipped file, and the bundled examples'
    allowlist admits it to the uploads sandbox, for the custom areas as for the
    region: the run reads the file the preview reads."""
    from ghsci.bundled_data import LAS_PALMAS_REGION_GEOJSON, bundled_data_locator

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    pop = uploads / "pop.tif"
    _make_pop_raster(pop)
    locator = bundled_data_locator(LAS_PALMAS_REGION_GEOJSON)
    result = validate_static_apply_config(
        _config(pop, None).model_copy(
            update={
                "region": RegionFromFile(path=locator),
                "custom_areas": CustomAreasConfig(path=locator),
            }
        ),
        **({"uploads_dir": uploads, "staging_dir": staging} if sandboxed else {}),
    )
    region = result.canonical_region_params
    areas = result.canonical_custom_areas_params
    assert region is not None and areas is not None
    region_path, areas_path = Path(region["path"]), Path(areas["source_path"])
    if sandboxed:
        assert region_path.is_relative_to(staging)
        assert areas_path.is_relative_to(staging)
        assert areas_path.read_bytes() == region_path.read_bytes()
    else:
        assert areas_path == region_path
        assert areas_path.is_file()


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

    with pytest.raises(UnresolvableConfigError, match="outside") as caught:
        validate_static_apply_config(cfg, uploads_dir=uploads, staging_dir=staging)
    # The failure screen links the refusal to its settings section.
    assert caught.value.context["error_code"] == "region_source_invalid"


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

    with pytest.raises(
        UnresolvableConfigError, match="single-file vector formats"
    ) as caught:
        validate_static_apply_config(cfg, uploads_dir=uploads, staging_dir=staging)
    # The failure screen links the refusal to its settings section.
    assert caught.value.context["error_code"] == "region_source_invalid"


@pytest.mark.unit
def test_osm_preset_default_params_merged_into_canonical(tmp_path: Path) -> None:
    """A preset-backed OSM source must arrive at apply with the preset's
    ``default_params`` merged via ``resolve_source_selection`` — reading the
    RAW selection params silently dropped them (a preset-only OSM source
    arrived empty and lost its pinned extract provider)."""
    pop = tmp_path / "pop.tif"
    _make_pop_raster(pop)
    cfg = make_project_config(
        population=make_population_source(
            params={"source_path": str(pop), "validate_as_cog": False}
        ),
        osm=SourceSelection(loader="osm_loader", preset="osm_geofabrik_planet_latest"),
    )
    result = validate_static_apply_config(cfg)
    assert result.canonical_osm_params["osm_extract_source"] == "Geofabrik"


@pytest.mark.unit
def test_non_empty_custom_data_rejected_at_apply(tmp_path: Path) -> None:
    """``custom_data`` sources have no loader wired into the apply chain yet.
    They must be REJECTED at static validation, not validated + snapshotted
    and then silently ignored mid-apply."""
    pop = tmp_path / "pop.tif"
    _make_pop_raster(pop)
    sources = make_project_sources(
        population=make_population_source(
            params={"source_path": str(pop), "validate_as_cog": False}
        ),
        custom_data=[
            SourceSelection(
                loader="raster_grid_loader",
                preset=None,
                metadata=DatasetMetadata(
                    title="My custom layer",
                    attribution="me",
                    license="CC0-1.0",
                    citations=["me 2026"],
                ),
                params={"source_path": "custom.tif"},
            )
        ],
    )
    cfg = make_project_config(sources=sources)
    with pytest.raises(UnresolvableConfigError, match="custom_data") as caught:
        validate_static_apply_config(cfg)
    # The failure screen links the refusal to its settings section.
    assert caught.value.context["error_code"] == "custom_data_unsupported"


@pytest.mark.unit
def test_gtfs_entry_missing_source_path_rejected(tmp_path: Path) -> None:
    """A GTFS entry without ``source_path`` fails static validation (the
    check moved here from the chain wiring so it runs before the project row exists)."""
    pop = tmp_path / "pop.tif"
    _make_pop_raster(pop)
    bad_gtfs = SourceSelection(
        loader="gtfs_loader",
        preset=None,
        metadata=DatasetMetadata(
            title="Bad GTFS",
            attribution="x",
            license="CC-BY-4.0",
            citations=["x"],
        ),
        params={"representative_date": "20240515"},  # no source_path
    )
    cfg = make_project_config(
        population=make_population_source(
            params={"source_path": str(pop), "validate_as_cog": False}
        ),
        gtfs=[bad_gtfs],
    )
    with pytest.raises(UnresolvableConfigError, match="source_path") as caught:
        validate_static_apply_config(cfg)
    # The failure screen links the refusal to its settings section.
    assert caught.value.context["error_code"] == "gtfs_source_invalid"


@pytest.mark.unit
def test_canonical_gtfs_params_carry_merged_entry_params(tmp_path: Path) -> None:
    """Without uploads mode, the static result still canonicalizes every GTFS
    entry (merged params, raw path) so the chain wiring consumes ONE shape."""
    pop = tmp_path / "pop.tif"
    feed = tmp_path / "feed.zip"
    _make_pop_raster(pop)
    feed.write_bytes(b"fake-gtfs-zip")
    cfg = make_project_config(
        population=make_population_source(
            params={"source_path": str(pop), "validate_as_cog": False}
        ),
        gtfs=[_gtfs_source(feed, legacy_no_direction_split=True)],
    )
    result = validate_static_apply_config(cfg)
    assert len(result.canonical_gtfs_params) == 1
    entry = result.canonical_gtfs_params[0]
    assert entry["source_path"] == str(feed)
    assert entry["representative_date"] == "20240515"
    assert entry["legacy_no_direction_split"] is True
    assert result.staged_paths == []  # no staging without uploads_dir


@pytest.mark.unit
def test_uploads_dir_stages_gtfs_feed_and_hashes_content(tmp_path: Path) -> None:
    """When uploads_dir is set, each GTFS feed .zip is staged through the
    SAME sandbox as the population raster + OSM PBF, the staged copy is
    tracked for cleanup, and the feed's bytes contribute to the apply
    identity."""
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    pop = uploads / "pop.tif"
    feed = uploads / "feed.zip"
    _make_pop_raster(pop)
    feed.write_bytes(b"fake-gtfs-zip")

    cfg = make_project_config(
        population=make_population_source(
            params={"source_path": str(pop), "validate_as_cog": False}
        ),
        gtfs=[_gtfs_source(feed)],
    )
    result = validate_static_apply_config(cfg, uploads_dir=uploads, staging_dir=staging)
    staged_feed = result.canonical_gtfs_params[0]["source_path"]
    assert staged_feed != str(feed)
    assert Path(staged_feed).is_relative_to(staging)
    assert staged_feed in result.staged_paths
    assert result.content_sha256 is not None

    # Identity changes when the GTFS bytes change.
    feed.write_bytes(b"DIFFERENT gtfs bytes")
    result2 = validate_static_apply_config(
        cfg, uploads_dir=uploads, staging_dir=staging
    )
    assert result.content_sha256 != result2.content_sha256, (
        "content_sha256 should change when GTFS bytes change — "
        "GTFS staging not folded into the apply identity"
    )


@pytest.mark.unit
def test_uploads_dir_rejects_gtfs_source_path_outside_sandbox(tmp_path: Path) -> None:
    """A GTFS feed path that resolves outside uploads_dir gets the same
    rejection as the population raster and the OSM PBF — closing the
    TOCTOU/symlink-escape window for operator-supplied GTFS paths."""
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    pop = uploads / "pop.tif"
    _make_pop_raster(pop)
    feed_outside = tmp_path / "outside.zip"
    feed_outside.write_bytes(b"outside")

    cfg = make_project_config(
        population=make_population_source(
            params={"source_path": str(pop), "validate_as_cog": False}
        ),
        gtfs=[_gtfs_source(feed_outside)],
    )
    with pytest.raises(UnresolvableConfigError, match="outside") as caught:
        validate_static_apply_config(cfg, uploads_dir=uploads, staging_dir=staging)
    # The failure screen links the refusal to its settings section.
    assert caught.value.context["error_code"] == "gtfs_source_invalid"


@pytest.mark.unit
def test_bundled_example_stages_local_inputs_and_preserves_auto_osm_mode(
    tmp_path: Path,
) -> None:
    """Bundled file inputs stage while provider-selected OSM stays declarative."""
    from ghsci.settings.examples import las_palmas_template

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()

    cfg = las_palmas_template()
    result = validate_static_apply_config(cfg, uploads_dir=uploads, staging_dir=staging)

    assert result.canonical_region_params is not None
    staged_region = Path(result.canonical_region_params["path"])
    assert staged_region.is_relative_to(staging)
    assert staged_region.stat().st_size > 0

    assert result.canonical_osm_params == {"osm_extract_source": "Geofabrik"}

    staged_pop = Path(result.canonical_pop_params["source_path"])
    assert staged_pop.is_relative_to(staging)
    assert staged_pop.stat().st_size > 0

    # Region + population tile + GTFS feed; OSM is downloaded during the run.
    assert len(result.staged_paths) == 3
    assert result.content_sha256 is not None


@pytest.mark.unit
def test_a_project_whose_name_no_longer_matches_is_refused_naming_general() -> None:
    """Data preparation refuses a configuration whose name or codename differs
    from the stored project's; the failure screen links that to General."""
    from types import SimpleNamespace
    from uuid import uuid4

    from ghsci.launch.data_preparation import prepare_data_preparation_inputs
    from ghsci.storage.ids import ProjectId

    config = make_project_config(name="Renamed", codename="renamed")
    stored = SimpleNamespace(
        get_project=lambda _pid: SimpleNamespace(codename="original", name="Original")
    )
    paths = SimpleNamespace(
        uploads_dir=None, uploads_max_size_bytes=None, staging_dir=None
    )

    with pytest.raises(UnresolvableConfigError, match="immutable") as caught:
        prepare_data_preparation_inputs(
            config=config, paths=paths, repo=stored, project_pid=ProjectId(uuid4())
        )
    assert caught.value.context["error_code"] == "project_identity_changed"
