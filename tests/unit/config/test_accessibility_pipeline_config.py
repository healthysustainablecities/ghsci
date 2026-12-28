"""Tier 2 — typed config sections for the OSM-derived pipeline.

Covers the loader-config sections (``sample_points`` / ``poi``) and the
per-indicator config surface (``indicators``: ``overrides`` + ``display``) that
replaced the shared ``accessibility`` section. (Open space has no config section —
its definition is fixed in code. Per-indicator *parameter* validation lives in
``test_accessibility_producers.py`` via ``indicator_params_by_slug``.)
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ghsci.settings import (
    IndicatorSettings,
    PoiConfig,
    SamplePointsConfig,
)
from ghsci.settings.serialization import (
    project_config_from_yaml,
    project_config_to_yaml,
)
from ghsci.testing import make_project_config


@pytest.mark.unit
@pytest.mark.parametrize(
    ("model", "bad_key"),
    [
        (SamplePointsConfig, "feature_type_id"),  # resolver-owned
        (PoiConfig, "region_record_ref"),  # resolver-owned
        (IndicatorSettings, "totally_unknown"),
    ],
)
def test_extra_forbid_rejects_unknown_and_resolver_owned_keys(
    model: type, bad_key: str
) -> None:
    with pytest.raises(ValidationError):
        model(**{bad_key: "x"})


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
            display={"sp_access_convenience_score": "hidden"},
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
    assert back.indicators.display == {"sp_access_convenience_score": "hidden"}
    assert back.poi.layer2_overlay_path == "/tmp/overlay.yaml"
