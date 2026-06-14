"""Tier 2 — YAML import/export round-trip + safety guards."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ghsci.settings import (
    CountryReference,
    CRSReference,
    ProjectConfig,
    RegionFromFile,
    RegionFromGeoJSON,
    RegionFromPlace,
    RegionFromWKT,
)
from ghsci.settings.serialization import (
    YamlParseError,
    project_config_from_yaml,
    project_config_to_yaml,
)
from ghsci.testing import make_population_source, make_project_config


def _config() -> ProjectConfig:
    return make_project_config(
        name="Sydney",
        codename="sydney",
        region=RegionFromPlace(query="Sydney"),
        metric_crs=CRSReference(id="EPSG:7856"),
        country=CountryReference(code="AU"),
        population=make_population_source(preset="ghs_pop_2023a", params={}),
    )


@pytest.mark.unit
def test_yaml_round_trip_preserves_config() -> None:
    text = project_config_to_yaml(_config())
    rebuilt = project_config_from_yaml(text)
    assert rebuilt == _config()


@pytest.mark.unit
@pytest.mark.parametrize(
    "region, expected",
    [
        (
            RegionFromWKT(wkt="POLYGON((0 0,1 0,1 1,0 1,0 0))"),
            "\n  kind: wkt",
        ),
        (
            RegionFromGeoJSON(
                geojson={
                    "type": "Polygon",
                    "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
                }
            ),
            "\n  kind: geojson",
        ),
    ],
)
def test_wkt_and_geojson_regions_round_trip_via_yaml(
    region: object, expected: str
) -> None:
    cfg = _config().model_copy(update={"region": region})
    text = project_config_to_yaml(cfg)
    rebuilt = project_config_from_yaml(text)
    assert expected in text
    assert rebuilt == cfg


@pytest.mark.unit
def test_file_region_source_crs_and_project_default_source_crs_round_trip_via_yaml() -> (
    None
):
    cfg = _config().model_copy(
        update={
            "region": RegionFromFile(path="/data/region.gpkg", source_crs="EPSG:3857"),
            "default_source_crs": CRSReference(id="EPSG:25830"),
        }
    )
    text = project_config_to_yaml(cfg)
    rebuilt = project_config_from_yaml(text)
    assert "source_crs: EPSG:3857" in text
    assert "default_source_crs:" in text
    assert rebuilt == cfg


@pytest.mark.unit
def test_yaml_export_uses_block_style() -> None:
    text = project_config_to_yaml(_config())
    # Block style: nested mappings use indented keys, not inline JSON-like
    # braces. Empty mappings/sequences are still allowed to use compact
    # ``{}`` / ``[]`` (PyYAML always emits those compactly).
    assert "name: Sydney" in text
    # Region renders as a block mapping (indented keys), not inline JSON braces.
    assert "region:\n  buffer_m:" in text
    assert "\n  kind: place" in text
    # Top-level keys land on their own line, never inlined.
    assert "name: Sydney\ncodename: sydney" in text


@pytest.mark.unit
def test_safe_load_rejects_python_tags() -> None:
    with pytest.raises(YamlParseError):
        # safe_load refuses !!python/object tags entirely.
        project_config_from_yaml(
            "!!python/object/apply:os.system\nargs: ['echo bad']\n"
        )


@pytest.mark.unit
def test_unknown_top_level_field_rejected() -> None:
    text = project_config_to_yaml(_config()) + "\nunexpected: 1\n"
    with pytest.raises(ValidationError):
        project_config_from_yaml(text)


@pytest.mark.unit
def test_empty_yaml_rejected() -> None:
    with pytest.raises(YamlParseError, match="empty"):
        project_config_from_yaml("   \n\n  ")


@pytest.mark.unit
def test_non_mapping_top_level_rejected() -> None:
    with pytest.raises(YamlParseError, match="mapping"):
        project_config_from_yaml("- one\n- two\n")
