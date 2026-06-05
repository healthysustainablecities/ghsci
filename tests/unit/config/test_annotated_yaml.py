"""Tier 2 — annotated YAML export (``project_config_to_annotated_yaml``).

The "edit / download config as YAML" surface renders the (possibly partial) draft
as readable YAML: short comments from a single catalog
(``ghsci.settings.yaml_comments.CONFIG_YAML_COMMENTS`` — the one place to edit
them) plus a blank line before each top-level section. Comments are advisory: the
output still parses (comment-free) back to the same data.
"""

from __future__ import annotations

import json

import pytest
import yaml

from ghsci.settings.project_config import ProjectConfig
from ghsci.settings.region import (
    RegionFromBounds,
    RegionFromFile,
    RegionFromGeoJSON,
    RegionFromPlace,
    RegionFromWKT,
)
from ghsci.settings.serialization import (
    project_config_from_yaml,
    project_config_to_annotated_yaml,
)
from ghsci.settings.yaml_comments import CONFIG_YAML_COMMENTS
from ghsci.testing import make_project_config


def _as_data(config: ProjectConfig) -> dict:
    return json.loads(config.model_dump_json(by_alias=True))


@pytest.mark.unit
def test_annotated_yaml_round_trips_to_equal_config() -> None:
    data = _as_data(make_project_config())
    out = project_config_to_annotated_yaml(data)
    # Comments are advisory — the data parses back losslessly.
    assert yaml.safe_load(out) == data
    assert project_config_from_yaml(out).model_dump(mode="json", by_alias=True) == data


@pytest.mark.unit
def test_blank_line_before_each_top_level_section() -> None:
    """Readability: a blank line separates each top-level key (but not the first)."""
    data = _as_data(make_project_config())
    lines = project_config_to_annotated_yaml(data).splitlines()
    assert lines[0] != ""  # no leading blank
    assert "" in lines  # there ARE blank separators
    # Every top-level key (column 0, not a comment/list) is preceded by a blank
    # line or a comment line — never butted directly against the previous value.
    for i, line in enumerate(lines):
        if i == 0 or not line or line.startswith((" ", "#", "-")):
            continue
        if ":" in line and not line.startswith(" "):
            prev = lines[i - 1]
            assert prev == "" or prev.lstrip().startswith("#"), (
                f"top-level key {line!r} not separated from {prev!r}"
            )


@pytest.mark.unit
def test_comments_come_from_the_catalog_only() -> None:
    """A custom catalog drives the comments; nothing leaks from model docstrings."""
    data = _as_data(make_project_config())
    out = project_config_to_annotated_yaml(data, comments={"name": "MY CUSTOM NOTE"})
    assert "# MY CUSTOM NOTE" in out
    # `region_buffer_m`'s long model docstring must NOT appear (it's not in the
    # injected catalog).
    assert "Edge-effect buffer applied to the study region" not in out


@pytest.mark.unit
def test_default_catalog_keeps_comments_short() -> None:
    data = _as_data(make_project_config())
    out = project_config_to_annotated_yaml(data)
    comment_lines = [
        ln.strip() for ln in out.splitlines() if ln.strip().startswith("#")
    ]
    assert comment_lines  # there are comments
    assert all(len(ln) <= 100 for ln in comment_lines)  # all short one-liners
    # Each comment text is a verbatim catalog entry.
    catalog_texts = set(CONFIG_YAML_COMMENTS.values())
    assert all(ln.lstrip("# ").strip() in catalog_texts for ln in comment_lines)


@pytest.mark.unit
@pytest.mark.parametrize(
    "region",
    [
        RegionFromBounds(bbox=(0.0, 0.0, 0.5, 0.5)),
        RegionFromPlace(query="Las Palmas", country_code="ES"),
        RegionFromWKT(wkt="POLYGON ((0 0, 1 0, 1 1, 0 1, 0 0))"),
        RegionFromGeoJSON(geojson={"type": "Point", "coordinates": [0, 0]}),
        RegionFromFile(path="boundary.gpkg"),
    ],
)
def test_each_region_kind_round_trips(region: object) -> None:
    data = _as_data(make_project_config().model_copy(update={"region": region}))
    out = project_config_to_annotated_yaml(data)
    assert yaml.safe_load(out) == data


@pytest.mark.unit
def test_sources_subsections_are_commented_and_separated() -> None:
    """`sources` subsections each carry a comment and a blank-line separator."""
    out = project_config_to_annotated_yaml(_as_data(make_project_config()))
    lines = out.splitlines()
    # The osm subsection comment is present...
    osm_comment = next(
        i for i, ln in enumerate(lines) if "OpenStreetMap (required)" in ln
    )
    # ...preceded by a blank line (separated from the population block).
    assert lines[osm_comment - 1] == ""
    # ...and the `osm:` key follows the comment.
    assert lines[osm_comment + 1].strip().startswith("osm:")


@pytest.mark.unit
def test_option_lists_appear_in_comments() -> None:
    out = project_config_to_annotated_yaml(_as_data(make_project_config()))
    assert "Geofabrik / BBBike / OSMfr / any" in out  # OSM extract options


@pytest.mark.unit
def test_uploaded_file_shows_original_name_and_labels_path_internal() -> None:
    cfg = make_project_config().model_copy(
        update={
            "region": RegionFromFile(
                path="uploads/3f9a2c.gpkg",
                original_filename="cork_boundary.gpkg",
                size_bytes=2_415_919,
            )
        }
    )
    out = project_config_to_annotated_yaml(_as_data(cfg))
    assert "# The file you uploaded." in out
    assert "original_filename: cork_boundary.gpkg" in out
    assert "auto-managed" in out  # the uuid `path` is labeled internal


@pytest.mark.unit
def test_partial_draft_annotates_only_present_keys() -> None:
    partial = {
        "name": "x",
        "codename": "x",
        "region": {"kind": "place", "query": "Rome"},
    }
    out = project_config_to_annotated_yaml(partial)
    assert yaml.safe_load(out) == partial


@pytest.mark.unit
def test_every_top_level_config_field_has_a_yaml_comment() -> None:
    """Every top-level ``ProjectConfig`` field must have a YAML comment, so a
    newly-added field forces a documentation decision instead of silently
    shipping uncommented (the catalog is hand-maintained against a growing
    model). Sub-field comments stay optional — only the top level is required."""
    top_level_commented = {key.split(".")[0] for key in CONFIG_YAML_COMMENTS}
    missing = set(ProjectConfig.model_fields) - top_level_commented
    assert not missing, (
        f"top-level ProjectConfig fields without a YAML comment: {sorted(missing)}. "
        "Add an entry to ghsci.settings.yaml_comments.CONFIG_YAML_COMMENTS."
    )
