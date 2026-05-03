"""Tier 2 — YAML import/export round-trip + safety guards."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ghsci.settings import (
    CountryReference,
    CRSReference,
    ProjectConfig,
    ProjectSources,
    RegionFromPlace,
    SourceSelection,
)
from ghsci.settings.serialization import (
    YamlParseError,
    project_config_from_yaml,
    project_config_to_yaml,
)


def _config() -> ProjectConfig:
    return ProjectConfig(
        name="Sydney",
        codename="sydney",
        region=RegionFromPlace(query="Sydney"),
        metric_crs=CRSReference(id="EPSG:7856"),
        target_year=2024,
        country=CountryReference(code="AU"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
            ),
        ),
    )


@pytest.mark.unit
def test_yaml_round_trip_preserves_config() -> None:
    text = project_config_to_yaml(_config())
    rebuilt = project_config_from_yaml(text)
    assert rebuilt == _config()


@pytest.mark.unit
def test_yaml_export_uses_block_style() -> None:
    text = project_config_to_yaml(_config())
    # Block style: nested mappings use indented keys, not inline JSON-like
    # braces. Empty mappings/sequences are still allowed to use compact
    # ``{}`` / ``[]`` (PyYAML always emits those compactly).
    assert "name: Sydney" in text
    assert "region:\n  kind: place" in text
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
