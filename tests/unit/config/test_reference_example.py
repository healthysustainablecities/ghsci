"""Tier 2 — the Las Palmas 2025 reference run is legacy GHSCI 4.16's own inputs.

Legacy's worked example (global-indicators 08f9614e,
``process/data/examples/ES_Las_Palmas_2025``) is the run the parity evidence in
``METHODOLOGY_DECISIONS.md`` was measured against. This built-in example carries
the same inputs, bundled and pinned by SHA-256, so every instance reads the same
bytes. The headline figures (379,235 people, 837 stops) need a full apply; the
nightly certification holds them.
"""

from __future__ import annotations

import json
from pathlib import Path

import geopandas as gpd
import pytest
import shapely

from ghsci._hashing import sha256_file
from ghsci.bundled_data import (
    PACKAGE_LOCATOR_PREFIX,
    bundled_data_path,
    example_asset_paths,
    resolve_source_locator,
)
from ghsci.settings.examples import (
    BUILTIN_EXAMPLE_CODENAMES,
    LAS_PALMAS_2025_CODENAME,
    LAS_PALMAS_CODENAME,
    las_palmas_2025_reference_template,
)
from ghsci.settings.project_config import ProjectConfig

#: The SHA-256 of each file as legacy ships it at 08f9614e: an oracle kept apart
#: from the pins in ``ghsci.bundled_data``, so a pin moved to match a changed file
#: still fails here.
_LEGACY_SHA256 = {
    "las_palmas_2025_osm_20260728.pbf": (
        "aecd4829d7ce51df92c06795f84ca7563f131fe0716d96ae86994b54cf0923b2"
    ),
    "las_palmas_2025_ghs_pop_e2025_r2023a.tif": (
        "228f6e3b48355a324e4422f2046c7d9308094684d7186d41f5906c36e0fe2764"
    ),
    "las_palmas_2025_gtfs_guaguas.zip": (
        "48915294d6adced371aebc6928d660ab60a31ae8525f4fabd51986dc4afcfb44"
    ),
    "las_palmas_2025_urban_centre_r2024a.gpkg": (
        "966b209a2d57382c035504c786a1db7df4889814d10ff1a31719529772cefb63"
    ),
    # Shared with the other example: legacy ships the same municipal boundary
    # and photographs in both of its Las Palmas examples.
    "las_palmas_region_boundary.geojson": (
        "837e21d5ae149c793add770c928f038a74388cb10a5a7fbbe05263debf60bd94"
    ),
    "las_palmas_report_cover.jpg": (
        "070021ff526fa11087b6d5f56935fa51f5661770bfc7fe74eb49231dcc48ca22"
    ),
    "las_palmas_report_introduction.jpg": (
        "1576091ef4498e53c21bacde7af44485143574ae1164486088b275622a52b87b"
    ),
}

#: Legacy's published figures for its reference run: the region's population
#: (every cell touching it, whole) and its density, a whole number per km².
_LEGACY_POPULATION = 379_235
_LEGACY_DENSITY_PER_KM2 = 10_192


def _locators(config: ProjectConfig) -> dict[str, str]:
    """Every bundled-asset locator in the config, by the key path holding it."""
    found: dict[str, str] = {}

    def walk(value: object, path: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                walk(child, f"{path}.{key}" if path else str(key))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{path}[{index}]")
        elif isinstance(value, str) and value.startswith(PACKAGE_LOCATOR_PREFIX):
            found[path] = value

    walk(config.model_dump(mode="json", by_alias=True), "")
    return found


@pytest.mark.unit
def test_reference_example_constructs_and_round_trips() -> None:
    cfg = las_palmas_2025_reference_template()
    dumped = cfg.model_dump(mode="json", by_alias=True)
    assert ProjectConfig.model_validate(dumped) == cfg


@pytest.mark.unit
def test_reference_example_is_a_second_builtin_example() -> None:
    cfg = las_palmas_2025_reference_template()
    assert cfg.codename == LAS_PALMAS_2025_CODENAME
    assert {LAS_PALMAS_CODENAME, LAS_PALMAS_2025_CODENAME} <= BUILTIN_EXAMPLE_CODENAMES
    assert cfg.name == "Las Palmas 2025 — reference run (legacy 4.16 inputs)"


@pytest.mark.unit
def test_reference_example_states_legacy_4_16s_settings() -> None:
    """``ES_Las_Palmas_2025.yml``: year 2025, EPSG:5635, the 1600 m study
    buffer, the Guaguas window 20250405-20250605 over legacy's 07:00-19:00, and
    the GHSCI 4.16 method on its 100 m grid."""
    cfg = las_palmas_2025_reference_template()
    assert cfg.target_year == 2025
    assert cfg.methodology == "legacy_v4_16"
    assert cfg.aggregation.method == "legacy_grid"
    assert cfg.metric_crs is not None and cfg.metric_crs.id == "EPSG:5635"
    assert cfg.region.kind == "file"
    assert cfg.region.buffer_m == 1600.0
    assert cfg.sample_points.origin_pop_threshold.enabled is True
    assert cfg.sample_points.origin_pop_threshold.value == 1.0
    (gtfs,) = cfg.sources.gtfs
    assert gtfs.params["date_range"] == ["20250405", "20250605"]
    assert gtfs.params["time_window"] == {"start": "07:00:00", "end": "19:00:00"}
    assert "20250405" <= gtfs.params["representative_date"] < "20250605"
    # Nothing is fetched: the map is legacy's own extract, not the latest one.
    assert "osm_extract_source" not in cfg.sources.osm.params
    assert "fetch" not in cfg.sources.population.params


@pytest.mark.unit
def test_new_projects_run_the_ghsci_method_and_the_reference_keeps_legacy() -> None:
    """ADR 0021: a project that states no method or grid runs the GHSCI method on
    the canonical grid (Settings › Aggregation › Custom). Legacy GHSCI 4.16 is
    opt-in, and the reference run opts in: it exists to reproduce legacy's
    figures."""
    reference = las_palmas_2025_reference_template()
    stated = reference.model_dump(mode="json", exclude={"methodology", "aggregation"})
    fresh = ProjectConfig.model_validate(stated)
    assert fresh.methodology == "legacy_v0"
    assert fresh.aggregation.method == "canonical"
    assert reference.methodology == "legacy_v4_16"
    assert reference.aggregation.method == "legacy_grid"


@pytest.mark.unit
def test_every_reference_input_is_bundled_and_pinned_by_sha256() -> None:
    """Each input is a ``package://`` locator that names its SHA-256, resolves
    to a file shipped in the package and in the sandbox allowlist, and the file
    has that digest — legacy's own digest for every file copied from legacy."""
    cfg = las_palmas_2025_reference_template()
    locators = _locators(cfg)
    assert {
        "region.path",
        "sources.population.params.source_path",
        "sources.osm.params.source_path",
        "sources.gtfs[0].params.source_path",
    } <= set(locators)

    data_dir = bundled_data_path("las_palmas_region_boundary.geojson").parent
    allowlist = example_asset_paths()
    for key_path, locator in locators.items():
        name, separator, digest = locator.removeprefix(
            PACKAGE_LOCATOR_PREFIX
        ).partition("@sha256:")
        assert separator, f"{key_path}: {locator!r} is not pinned by sha256"
        resolved = Path(str(resolve_source_locator(locator))).resolve()
        assert resolved.parent == data_dir.resolve(), key_path
        assert resolved in allowlist, key_path
        assert sha256_file(resolved) == digest, key_path
        if name in _LEGACY_SHA256:
            assert digest == _LEGACY_SHA256[name], f"{key_path}: not legacy's file"
    assert {
        locators["sources.osm.params.source_path"],
        locators["sources.population.params.source_path"],
        locators["sources.gtfs[0].params.source_path"],
    } == {
        f"{PACKAGE_LOCATOR_PREFIX}{name}@sha256:{_LEGACY_SHA256[name]}"
        for name in (
            "las_palmas_2025_osm_20260728.pbf",
            "las_palmas_2025_ghs_pop_e2025_r2023a.tif",
            "las_palmas_2025_gtfs_guaguas.zip",
        )
    }


@pytest.mark.unit
def test_every_reference_source_records_its_provenance_and_licence() -> None:
    """Origin, date, legacy commit and digest travel with each source, and its
    licence as legacy states it."""
    cfg = las_palmas_2025_reference_template()
    sources = {
        "osm": cfg.sources.osm,
        "population": cfg.sources.population,
        "gtfs": cfg.sources.gtfs[0],
    }
    for slot, source in sources.items():
        meta = source.metadata
        assert meta is not None, slot
        assert meta.notes is not None and "08f9614e" in meta.notes, slot
        digest = str(source.params["source_path"]).rpartition("@sha256:")[2]
        assert digest in meta.notes, slot
        assert meta.retrieved_at is not None, slot
    assert cfg.sources.osm.metadata is not None
    assert cfg.sources.osm.metadata.license == "ODbL-1.0"
    assert cfg.sources.population.metadata is not None
    assert cfg.sources.population.metadata.license == "CC-BY-4.0"
    assert "E2025" in str(cfg.sources.population.metadata.title)
    assert "R2023A" in str(cfg.sources.population.metadata.title)
    # Guaguas ships its feed with no licence statement; the example says so
    # rather than naming one.
    gtfs_meta = cfg.sources.gtfs[0].metadata
    assert gtfs_meta is not None and gtfs_meta.license is not None
    assert "not stated" in gtfs_meta.license.lower()
    assert cfg.description is not None
    assert "licence" in cfg.description.lower()


@pytest.mark.unit
def test_reference_region_has_legacys_area() -> None:
    """The municipality ∩ GHS-UCDB R2024A, measured in the plane of EPSG:5635
    as legacy measures it.

    The tolerance comes from legacy's own figures: its density is the whole-cell
    population over this area, rounded to a whole number, so 379,235 people at
    10,192 per km² put the area between 37.2072 and 37.2109 km². 1,000 m² either
    side of the derived 37.2106 km² is a tenth of one 100 m cell, and the check
    on legacy's density holds the area to legacy's band whatever the tolerance.
    """
    cfg = las_palmas_2025_reference_template()
    region = gpd.read_file(str(resolve_source_locator(cfg.region.path)))
    assert len(region) == 1
    geometry = region.geometry.iloc[0]
    assert geometry.geom_type == "MultiPolygon" and geometry.is_valid
    area_km2 = float(region.to_crs("EPSG:5635").area.sum()) / 1e6
    assert area_km2 == pytest.approx(37.2106, abs=0.001)
    assert round(_LEGACY_POPULATION / area_km2) == _LEGACY_DENSITY_PER_KM2


@pytest.mark.unit
def test_reference_osm_covers_its_network_with_whole_streets(tmp_path: Path) -> None:
    """The network loader's own extraction, on the area it will ask for: the
    region buffered as ``legacy_v4_16`` buffers it, plus OSMnx's 500 m guard.

    Legacy's extract is an ``osmconvert`` clip of the municipality buffered by
    2,500 m, kept without whole streets. It holds for this region with 25-50 m
    to spare on its tightest side; the other Las Palmas region (62.99 km²) is
    refused (671 missing nodes), which is why this example has legacy's region
    too. A refusal here is the refusal every instance would hit at Network.
    """
    from ghsci.indicators.methodology import resolve_methodology
    from ghsci.loaders.builtins.network import _guard_polygon
    from ghsci.loaders.builtins.network_profiles import resolve_profile
    from ghsci.loaders.builtins.osm_network_extract import extract_network_xml
    from ghsci.roi._geometry import buffer_polygon

    cfg = las_palmas_2025_reference_template()
    region = shapely.union_all(
        gpd.read_file(str(resolve_source_locator(cfg.region.path)))
        .to_crs("EPSG:4326")
        .geometry.to_numpy()
    )
    assert cfg.metric_crs is not None
    buffered = buffer_polygon(
        region,
        cfg.region.buffer_m,
        crs=cfg.metric_crs.id,
        quad_segs=resolve_methodology(cfg.methodology).region_buffer_quad_segs,
    )
    min_x, min_y, max_x, max_y = _guard_polygon(buffered).bounds

    _, manifest = extract_network_xml(
        source_pbf=Path(
            str(resolve_source_locator(cfg.sources.osm.params["source_path"]))
        ),
        required_bounds=(float(min_x), float(min_y), float(max_x), float(max_y)),
        profile=resolve_profile(cfg.street_network.profile),
        work_dir=tmp_path,
        # legacy_v4_16 folds the network, which needs the PBF in type-then-id order.
        require_sorted=True,
    )
    assert manifest.source_replication_timestamp == "2026-07-28T20:21:00Z"


@pytest.mark.unit
def test_reference_example_stages_every_input_for_apply(tmp_path: Path) -> None:
    """The apply ingress resolves each pinned locator and stages the file: the
    map too, which the other example downloads during the run."""
    from ghsci.orchestration.resolver.source_canonicalization import (
        validate_static_apply_config,
    )

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()

    result = validate_static_apply_config(
        las_palmas_2025_reference_template(), uploads_dir=uploads, staging_dir=staging
    )

    staged_osm = Path(result.canonical_osm_params["source_path"])
    assert staged_osm.is_relative_to(staging)
    assert sha256_file(staged_osm) == _LEGACY_SHA256["las_palmas_2025_osm_20260728.pbf"]
    # Region + population tile + map + timetable.
    assert len(result.staged_paths) == 4
    assert result.content_sha256 is not None


@pytest.mark.unit
def test_reference_example_carries_no_install_absolute_path() -> None:
    import ghsci

    dump = json.dumps(las_palmas_2025_reference_template().model_dump(mode="json"))
    assert str(Path(ghsci.__file__).resolve().parent) not in dump
