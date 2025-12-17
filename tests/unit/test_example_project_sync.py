import types
from pathlib import Path

import pytest


def make_fake_settings(data_dir: Path):
    core = types.SimpleNamespace()
    core.data_dir = data_dir
    return types.SimpleNamespace(core=core)


def test_ensure_example_data_copies_missing(tmp_path, monkeypatch):
    # Arrange: source repo-level data
    src_data = tmp_path / "repo_data"
    (src_data / "osm").mkdir(parents=True)
    (src_data / "population").mkdir(parents=True)
    (src_data / "regions").mkdir(parents=True)
    (src_data / "pois").mkdir(parents=True)

    (src_data / "osm" / "example_las_palmas_2023_osm_20230221.pbf").write_bytes(b"osm")
    # modern population file present
    (
        src_data / "population" / "GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17.tif"
    ).write_bytes(b"pop")
    (src_data / "regions" / "example_las_palmas_region.geojson").write_text("{}")
    (src_data / "pois" / "osm_destination_definitions.csv").write_text("key,value\n")

    # Project dir without data
    project_dir = tmp_path / "project_example"
    project_dir.mkdir()

    # Patch get_settings to point to our temp repo data
    from ghsci.settings import example_defaults
    from ghsci.settings.state import get_settings as _get_settings

    def _patched_get_settings():
        return make_fake_settings(src_data)

    monkeypatch.setattr("ghsci.settings.state.get_settings", _patched_get_settings)

    # Act
    summary = example_defaults.ensure_example_data(project_dir)

    # Assert: files copied
    assert (
        project_dir / "data" / "osm" / "example_las_palmas_2023_osm_20230221.pbf"
    ).exists()
    assert (
        project_dir
        / "data"
        / "population"
        / "GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17.tif"
    ).exists()
    assert (
        project_dir / "data" / "regions" / "example_las_palmas_region.geojson"
    ).exists()
    assert (project_dir / "data" / "pois" / "osm_destination_definitions.csv").exists()
    assert summary["copied"]


def test_ensure_example_data_no_overwrite_and_legacy_population(tmp_path, monkeypatch):
    # Arrange: only legacy population available
    src_data = tmp_path / "repo_data"
    (src_data / "population").mkdir(parents=True)
    (src_data / "osm").mkdir(parents=True)
    (src_data / "regions").mkdir(parents=True)
    (src_data / "pois").mkdir(parents=True)

    (src_data / "osm" / "example_las_palmas_2023_osm_20230221.pbf").write_bytes(b"osm")
    (
        src_data / "population" / "GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17.tif"
    ).write_bytes(b"legacy")
    (src_data / "regions" / "example_las_palmas_region.geojson").write_text("{}")
    # Skip pois file to trigger fallback write

    project_dir = tmp_path / "project_example"
    # Pre-create destination files to test no-overwrite
    (project_dir / "data" / "osm").mkdir(parents=True)
    dest_osm = project_dir / "data" / "osm" / "example_las_palmas_2023_osm_20230221.pbf"
    dest_osm.write_bytes(b"existing")

    from ghsci.settings import example_defaults

    def _patched_get_settings():
        return make_fake_settings(src_data)

    monkeypatch.setattr("ghsci.settings.state.get_settings", _patched_get_settings)

    # Act
    summary = example_defaults.ensure_example_data(project_dir)

    # Assert: OSM not overwritten
    assert dest_osm.read_bytes() == b"existing"
    # Legacy population used
    assert (
        project_dir
        / "data"
        / "population"
        / "GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17.tif"
    ).exists()
    # POIs fallback written
    assert (project_dir / "data" / "pois" / "osm_destination_definitions.csv").exists()
    assert any("population" in p for p in summary["copied"]) or any(
        "population" in p for p in summary["existing"]
    )
