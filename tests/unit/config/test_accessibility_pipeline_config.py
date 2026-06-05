"""Tier 2 — typed accessibility-pipeline config sections.

Covers the fast-follow that replaced the untyped ``ProjectSources.*_overrides``
dicts with typed top-level sections (``sample_points`` / ``accessibility`` /
``poi`` / ``open_space``): byte-identical defaults, ``extra="forbid"`` rejecting
both unknown and resolver-owned keys, ``PositiveFloat`` / ``Literal`` validation,
YAML round-trip, and the removal of the old dict knobs from ``ProjectSources``.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ghsci.settings import (
    AccessibilityConfig,
    OpenSpaceConfig,
    PoiConfig,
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

    acc = AccessibilityConfig()
    assert acc.accessibility_distance_m == 1500.0
    assert acc.density_buffer_m == 1000.0
    assert acc.intersection_count_tolerance_m is None
    assert acc.density_formula == "network_buffer_sum"

    poi = PoiConfig()
    assert poi.who_destinations_path is None
    assert poi.layer2_overlay_path is None
    assert poi.id_presets_dir is None

    osc = OpenSpaceConfig()
    assert osc.base_taxonomy == "v2"
    assert osc.overlay_path is None


@pytest.mark.unit
@pytest.mark.parametrize(
    ("model", "bad_key"),
    [
        (SamplePointsConfig, "feature_type_id"),  # resolver-owned
        (SamplePointsConfig, "grid_crs"),  # resolver-owned
        (SamplePointsConfig, "origin_model"),  # lives on street_network
        (AccessibilityConfig, "pop_attribute_key"),  # resolver-owned
        (AccessibilityConfig, "poi_crs"),  # resolver-owned
        (PoiConfig, "region_record_ref"),  # resolver-owned
        (PoiConfig, "source_record_ref_prefix"),  # id-stability, resolver-owned
        (OpenSpaceConfig, "feature_type_id"),  # resolver-owned
        (AccessibilityConfig, "totally_unknown"),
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
@pytest.mark.parametrize(
    "kwargs",
    [
        {"accessibility_distance_m": 0},
        {"density_buffer_m": -1},
        {"intersection_count_tolerance_m": 0},
    ],
)
def test_accessibility_distances_must_be_positive(kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        AccessibilityConfig(**kwargs)


@pytest.mark.unit
def test_literals_reject_unknown_values() -> None:
    AccessibilityConfig(density_formula="unique_cell_mean")  # valid
    with pytest.raises(ValidationError):
        AccessibilityConfig(density_formula="mean")
    OpenSpaceConfig(base_taxonomy="legacy_v0")  # valid
    with pytest.raises(ValidationError):
        OpenSpaceConfig(base_taxonomy="v3")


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
        accessibility=AccessibilityConfig(
            density_formula="unique_cell_mean", accessibility_distance_m=500.0
        ),
        poi=PoiConfig(layer2_overlay_path="/tmp/overlay.yaml"),
        open_space=OpenSpaceConfig(base_taxonomy="legacy_v0"),
    )
    text = project_config_to_yaml(cfg)
    assert "sample_points:" in text
    assert "accessibility:" in text

    back = project_config_from_yaml(text)
    assert back.sample_points.interval_m == 50.0
    assert back.sample_points.clip_to_grid_cells is True
    assert back.accessibility.density_formula == "unique_cell_mean"
    assert back.accessibility.accessibility_distance_m == 500.0
    assert back.poi.layer2_overlay_path == "/tmp/overlay.yaml"
    assert back.open_space.base_taxonomy == "legacy_v0"


@pytest.mark.unit
def test_omitted_sections_default_to_prior_behaviour() -> None:
    cfg = make_project_config()
    assert cfg.sample_points == SamplePointsConfig()
    assert cfg.accessibility == AccessibilityConfig()
    assert cfg.poi == PoiConfig()
    assert cfg.open_space == OpenSpaceConfig()
