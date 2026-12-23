"""Tier 2 — tests for spatial validation, YAML 1.2, Accept negotiation, and pure draft migrations."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from pydantic import ValidationError

from ghsci.api.routes.config import _prefers_yaml
from ghsci.settings.aggregation import RegularGridAggregation
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.settings.draft import normalize_draft
from ghsci.settings.region import RegionFromFile, RegionFromGeoJSON, RegionFromWKT
from ghsci.settings.serialization import (
    YamlParseError,
    project_config_from_yaml,
    project_config_to_annotated_yaml,
    project_config_to_yaml,
)
from ghsci.testing import make_project_config

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("bad_crs", ["EPSG", "EPSG:", ":4326", "4326", " : "])
def test_crs_code_rejects_invalid_authority_codes(bad_crs: str) -> None:
    with pytest.raises(ValidationError, match="AUTHORITY:CODE"):
        RegionFromFile(path="/tmp/r.gpkg", source_crs=bad_crs)
    with pytest.raises(ValidationError, match="AUTHORITY:CODE"):
        RegionFromWKT(wkt="POLYGON ((0 0, 1 0, 1 1, 0 0))", crs=bad_crs)
    with pytest.raises(ValidationError, match="AUTHORITY:CODE"):
        CustomAreasConfig(path="/tmp/a.gpkg", source_crs=bad_crs)
    with pytest.raises(ValidationError, match="AUTHORITY:CODE"):
        RegularGridAggregation(grid_crs=bad_crs)


def test_custom_areas_blank_source_crs_coerces_to_none() -> None:
    cfg = CustomAreasConfig(path="/tmp/a.gpkg", source_crs="   ")
    assert cfg.source_crs is None


def test_region_geojson_and_wkt_structural_validation() -> None:
    with pytest.raises(ValidationError, match="geojson 'type'"):
        RegionFromGeoJSON(geojson={"type": "Point", "coordinates": [0, 0]})
    with pytest.raises(ValidationError, match="geojson 'type'"):
        RegionFromGeoJSON(geojson={"not": "geojson"})
    valid = RegionFromGeoJSON(
        geojson={
            "type": "Polygon",
            "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
        }
    )
    assert valid.geojson["type"] == "Polygon"

    with pytest.raises(ValidationError, match="non-empty"):
        RegionFromWKT(wkt="   ")


def test_yaml_1_2_preserves_unquoted_norway_country_code() -> None:
    """YAML 1.1 (PyYAML) parses unquoted `NO` as boolean False; YAML 1.2 keeps 'NO'."""
    cfg = make_project_config(country={"code": "NO"})
    dumped = project_config_to_yaml(cfg)
    # Simulate an unquoted YAML 1.2 document authored by a user in Norway.
    unquoted = dumped.replace("'NO'", "NO").replace('"NO"', "NO")
    parsed = project_config_from_yaml(unquoted)
    assert parsed.country is not None
    assert parsed.country.code == "NO"


def test_annotate_rejects_excessive_nesting_depth() -> None:
    nested: dict[str, Any] = {}
    cur = nested
    for _ in range(40):
        nxt: dict[str, Any] = {}
        cur["a"] = nxt
        cur = nxt
    with pytest.raises(ValueError, match="maximum annotation depth"):
        project_config_to_annotated_yaml(nested)


def test_annotate_handles_non_string_dict_keys() -> None:
    rendered = project_config_to_annotated_yaml({1: {"b": 3}})  # type: ignore[dict-item]
    assert "b: 3" in rendered


@pytest.mark.parametrize(
    ("accept", "expected"),
    [
        ("", False),
        ("application/json", False),
        ("application/yaml", True),
        ("application/x-yaml", True),
        ("text/x-yaml", True),
        ("application/json, application/yaml;q=0.1", False),
        ("application/json;q=0.5, application/yaml;q=0.9", True),
        ("application/yaml;q=0", False),
        ("application/json, application/yaml;q=1.5", False),
        ("application/json, application/yaml;q=inf", False),
        ("application/yaml;q=0.1, */*", False),
        ("application/yaml;q=0.1, application/*", False),
        ("application/yaml, */*;q=0.5", True),
    ],
)
def test_accept_header_prefers_yaml_respects_q_weights(
    accept: str, expected: bool
) -> None:
    assert _prefers_yaml(accept) is expected


def test_normalize_draft_is_pure_and_logs_applied_steps(
    caplog: pytest.LogCaptureFixture,
) -> None:
    original: dict[str, object] = {
        "name": "Legacy",
        "accessibility": {"obsolete": True},
        "indicators": {"disabled": ["foo"], "display": {}},
        "population": {
            "grid_method": "canonical",
            "active_grid_name": "g1_mollweide_100m",
        },
    }
    snapshot = {
        "name": "Legacy",
        "accessibility": {"obsolete": True},
        "indicators": {"disabled": ["foo"], "display": {}},
        "population": {
            "grid_method": "canonical",
            "active_grid_name": "g1_mollweide_100m",
        },
    }

    with caplog.at_level(logging.DEBUG, logger="ghsci.settings.draft"):
        normalized = normalize_draft(original)

    # Caller's dict and nested dicts were never mutated in place.
    assert original == snapshot
    assert "accessibility" not in normalized
    assert normalized["indicators"] == {"display": {}}
    assert normalized["aggregation"] == {
        "method": "canonical",
        "active_grid_name": "g1_mollweide_100m",
    }
    assert any(
        "normalized legacy project draft" in rec.message for rec in caplog.records
    )

    # Already-clean drafts return the exact same object with no copy.
    assert normalize_draft(normalized) is normalized

    # Unhashable malformed grid_method passes through without TypeError.
    malformed: dict[str, object] = {"population": {"grid_method": {"bad": 1}}}
    migrated = normalize_draft(malformed)
    assert migrated["aggregation"] == {"method": {"bad": 1}}


def test_region_geojson_unhashable_type_raises_validation_error() -> None:
    """Unhashable geojson['type'] must raise ValidationError (422), not TypeError (500)."""
    with pytest.raises(ValidationError):
        RegionFromGeoJSON(geojson={"type": ["Polygon"]})
    with pytest.raises(ValidationError):
        RegionFromGeoJSON(geojson={"type": {"nested": "Polygon"}})


def test_project_config_from_yaml_deep_nesting_raises_yaml_parse_error() -> None:
    """Deeply nested YAML must surface YamlParseError (422), not RecursionError (500)."""
    deep_yaml = "[" * 1500 + "]" * 1500
    with pytest.raises(YamlParseError):
        project_config_from_yaml(deep_yaml)


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("application/yaml, */*", True),
        ("application/yaml, application/*", True),
        ("application/yaml;q=0.8, */*;q=0.8", True),
        ("application/yaml;q=0.5, */*;q=0.8", False),
        ("application/yaml, application/json", False),
    ],
)
def test_prefers_yaml_rfc9110_specificity_vs_wildcards(
    header: str, expected: bool
) -> None:
    assert _prefers_yaml(header) is expected
