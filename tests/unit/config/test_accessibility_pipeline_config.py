"""Tier 2 — typed config sections for the OSM-derived pipeline.

Covers the loader-config sections (``sample_points`` / ``poi``) and the
per-indicator config surface (``indicators``: ``overrides`` + ``disabled``) that
replaced the shared ``accessibility`` section: defaults, ``extra="forbid"``
rejecting unknown/resolver-owned keys, YAML round-trip, and the removal of the
old override dicts from ``ProjectSources``. (Open space has no config section —
its definition is fixed in code. Per-indicator *parameter* validation lives in
``test_accessibility_producers.py`` via ``indicator_params_by_slug``.)
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from ghsci.settings import (
    IndicatorSettings,
    PoiConfig,
    ProjectConfig,
    ProjectSources,
    SamplePointsConfig,
)
from ghsci.settings.serialization import (
    project_config_from_yaml,
    project_config_to_yaml,
)
from ghsci.testing import make_project_config


@pytest.mark.unit
def test_defaults_are_byte_identical_to_prior_dict_defaults() -> None:
    sp = SamplePointsConfig()
    assert sp.interval_m == 30.0
    assert sp.clip_to_grid_cells is False
    assert sp.dedup_coincident is False

    ind = IndicatorSettings()
    assert ind.overrides == {}
    assert ind.disabled == []

    poi = PoiConfig()
    assert poi.who_destinations_path is None
    assert poi.layer2_overlay_path is None
    assert poi.id_presets_dir is None


@pytest.mark.unit
@pytest.mark.parametrize(
    ("model", "bad_key"),
    [
        (SamplePointsConfig, "feature_type_id"),  # resolver-owned
        (SamplePointsConfig, "grid_crs"),  # resolver-owned
        (SamplePointsConfig, "origin_model"),  # lives on street_network
        (PoiConfig, "region_record_ref"),  # resolver-owned
        (PoiConfig, "source_record_ref_prefix"),  # id-stability, resolver-owned
        (IndicatorSettings, "totally_unknown"),
    ],
)
def test_extra_forbid_rejects_unknown_and_resolver_owned_keys(
    model: type, bad_key: str
) -> None:
    with pytest.raises(ValidationError):
        model(**{bad_key: "x"})


@pytest.mark.unit
@pytest.mark.parametrize(
    ("kwargs"),
    [
        {"interval_m": 0},
        {"interval_m": -5},
    ],
)
def test_sample_points_interval_must_be_positive(kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        SamplePointsConfig(**kwargs)


@pytest.mark.unit
def test_indicator_settings_overrides_are_permissive_at_authoring() -> None:
    """``IndicatorSettings`` is permissive (draft-friendly): an arbitrary
    per-slug override dict is accepted here; it is validated against the
    indicator's parameter schema only at apply (``indicator_params_by_slug``)."""
    ind = IndicatorSettings(
        overrides={"sp_distance_convenience_m": {"accessibility_distance_m": 500}},
        disabled=["sp_access_fresh_food_market_score"],
    )
    assert ind.overrides["sp_distance_convenience_m"]["accessibility_distance_m"] == 500
    assert ind.disabled == ["sp_access_fresh_food_market_score"]


@pytest.mark.unit
def test_project_sources_no_longer_accepts_override_dicts() -> None:
    """The old dict knobs are removed; ``extra="forbid"`` makes a stale config
    fail loud rather than silently ignoring the section."""
    for removed in (
        "sample_points_overrides",
        "accessibility_overrides",
        "poi_overrides",
        "open_space_overrides",
    ):
        assert removed not in ProjectSources.model_fields


@pytest.mark.unit
def test_sections_round_trip_through_yaml() -> None:
    cfg = make_project_config(
        sample_points=SamplePointsConfig(interval_m=50.0, clip_to_grid_cells=True),
        indicators=IndicatorSettings(
            overrides={
                "sp_distance_convenience_m": {
                    "accessibility_distance_m": 500.0,
                    "sample_point_snap": "two_node_interpolation",
                }
            },
            disabled=["sp_access_convenience_score"],
        ),
        poi=PoiConfig(layer2_overlay_path="/tmp/overlay.yaml"),
    )
    text = project_config_to_yaml(cfg)
    assert "sample_points:" in text
    assert "indicators:" in text

    back = project_config_from_yaml(text)
    assert back.sample_points.interval_m == 50.0
    assert back.sample_points.clip_to_grid_cells is True
    ov = back.indicators.overrides["sp_distance_convenience_m"]
    assert ov["accessibility_distance_m"] == 500.0
    assert ov["sample_point_snap"] == "two_node_interpolation"
    assert back.indicators.disabled == ["sp_access_convenience_score"]
    assert back.poi.layer2_overlay_path == "/tmp/overlay.yaml"


@pytest.mark.unit
def test_omitted_sections_default_to_prior_behaviour() -> None:
    cfg = make_project_config()
    assert cfg.sample_points == SamplePointsConfig()
    assert cfg.indicators == IndicatorSettings()
    assert cfg.poi == PoiConfig()


@pytest.mark.unit
def test_stale_accessibility_draft_is_forward_migrated() -> None:
    """A draft saved before the accessibility→indicators rename carries an
    ``accessibility`` key the strict model rejects. ``normalize_draft`` drops it
    (forward migration) so the draft validates again — fixes the silent
    'incomplete' / 'Finish configuring' state on existing projects."""
    from ghsci.settings.draft import normalize_draft

    valid = make_project_config().model_dump(mode="json")
    stale = {
        **valid,
        "accessibility": {  # removed section from the old schema
            "accessibility_distance_m": 1500.0,
        },
    }
    # Strict validation rejects the stale key …
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(stale)
    # … but the normalized draft validates (and is unchanged when already clean).
    ProjectConfig.model_validate(normalize_draft(dict(stale)))
    assert "accessibility" not in normalize_draft(dict(stale))
    assert normalize_draft(dict(valid)) == valid


@pytest.mark.unit
def test_stale_street_network_backend_fields_are_forward_migrated() -> None:
    """Saved drafts from the former selectable-reader pipeline self-heal."""
    from ghsci.settings.draft import normalize_draft

    valid = make_project_config().model_dump(mode="json")
    stale = dict(valid)
    stale_network = dict(valid["street_network"])
    stale_network.update(
        {
            "reader": "overpass",
            "overpass_date": None,
            "overpass_max_age_days": 30,
            "edge_filter_overrides": ["motorway"],
            "overpass_filter_override": '["highway"]["area"!="yes"]',
        }
    )
    stale["street_network"] = stale_network

    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(stale)

    normalized = normalize_draft(stale)
    assert normalized is stale
    assert normalized["street_network"] == valid["street_network"]
    assert (
        ProjectConfig.model_validate(normalized).street_network.profile
        == (valid["street_network"]["profile"])
    )


@pytest.mark.unit
def test_persisted_snapshot_json_is_forward_migrated_without_rewriting_it() -> None:
    """Pinned workflows created before a deploy remain safely resumable."""
    from ghsci.settings.draft import project_config_from_stored_json

    valid = make_project_config().model_dump(mode="json")
    stale = dict(valid)
    stale["street_network"] = {
        **valid["street_network"],
        "reader": "pyrosm",
        "overpass_max_age_days": 30,
    }
    stored = json.dumps(stale)

    config = project_config_from_stored_json(stored)

    assert config.street_network == make_project_config().street_network
    assert '"reader": "pyrosm"' in stored


@pytest.mark.unit
def test_draft_migration_does_not_hide_unknown_or_malformed_network_settings() -> None:
    """Only retired fields migrate; strict validation still catches mistakes."""
    from ghsci.settings.draft import normalize_draft

    valid = make_project_config().model_dump(mode="json")
    unknown = dict(valid)
    unknown["street_network"] = {
        **valid["street_network"],
        "readre": "overpass",
    }
    normalized_unknown = normalize_draft(unknown)
    assert normalized_unknown["street_network"]["readre"] == "overpass"
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(normalized_unknown)

    malformed = dict(valid)
    malformed["street_network"] = "walking"
    assert normalize_draft(malformed)["street_network"] == "walking"
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(malformed)
