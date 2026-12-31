"""Tier 2 — YAML import/export round-trip + safety guards."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ghsci.settings import (
    CountryReference,
    CRSReference,
    MetricCRS,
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
        metric_crs=MetricCRS(id="EPSG:7856"),
        country=CountryReference(code="AU"),
        population=make_population_source(preset="ghs_pop_2023a", params={}),
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("update", "fragments"),
    [
        # Block style: nested mappings are indented keys, never inline braces.
        pytest.param(
            {},
            (
                "name: Sydney\ncodename: sydney",
                "region:\n  buffer_m:",
                "\n  kind: place",
            ),
            id="place",
        ),
        pytest.param(
            {"region": RegionFromWKT(wkt="POLYGON((0 0,1 0,1 1,0 1,0 0))")},
            ("\n  kind: wkt",),
            id="wkt",
        ),
        pytest.param(
            {
                "region": RegionFromGeoJSON(
                    geojson={
                        "type": "Polygon",
                        "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
                    }
                )
            },
            ("\n  kind: geojson",),
            id="geojson",
        ),
        pytest.param(
            {
                "region": RegionFromFile(
                    path="/data/region.gpkg", source_crs="EPSG:3857"
                ),
                "default_source_crs": CRSReference(id="EPSG:25830"),
            },
            ("source_crs: EPSG:3857", "default_source_crs:"),
            id="file_with_source_crs",
        ),
    ],
)
def test_yaml_round_trip_preserves_config(
    update: dict[str, object], fragments: tuple[str, ...]
) -> None:
    cfg = _config().model_copy(update=update)
    text = project_config_to_yaml(cfg)
    for fragment in fragments:
        assert fragment in text
    assert project_config_from_yaml(text) == cfg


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
